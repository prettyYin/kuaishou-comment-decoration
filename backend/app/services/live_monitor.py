from __future__ import annotations

import copy
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_str
from app.database import get_active
from app.models.auth import Brand
from app.models.base import utcnow_naive
from app.models.live import LiveRoom, LiveStatusLog
from app.models.system import KuaishouOAuthAccount, SystemConfig
from app.services.feishu import SHANGHAI_TZ, send_group_notification
from app.services.credential_pool import decrypt_pool_item_payload, get_active_pool_items
from app.services.kuaishou_oauth import (
    get_decrypted_credential,
    get_valid_access_token,
    get_valid_access_token_for_brand,
    refresh_oauth_account,
)
from app.services.sandbase import (
    SANDBASE_USER_LIVE_INFO_PATH,
    _get_sandbase_candidates,
    build_sandbase_endpoint,
    create_sandbase_http_client,
    fetch_user_live_info,
    get_sandbase_api_key,
    get_sandbase_network_config,
)

_ORIGINAL_HTTPX_CLIENT = httpx.Client
_CACHE_LOCK = threading.Lock()
_ROOM_ADV_HINT: dict[str, str] = {}
_DSP_TALENTS_CACHE: dict[tuple[int | None, int | None], tuple[float, list[dict[str, Any]]]] = {}
_DSP_TALENTS_CACHE_TTL_SEC = 60.0


def clear_live_monitor_caches() -> None:
    with _CACHE_LOCK:
        _ROOM_ADV_HINT.clear()
        _DSP_TALENTS_CACHE.clear()


def seed_room_adv_hint(user_id: str | None, advertiser_id: str | None) -> None:
    uid = str(user_id or "").strip()
    adv = str(advertiser_id or "").strip()
    if uid and adv:
        with _CACHE_LOCK:
            _ROOM_ADV_HINT[uid] = adv

DSP_LIVE_USERINFO_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/promotion/mapi/live/userInfo/list"
)
DSP_LIVE_KUAISHOP_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/promotion/map/live/userInfo/kuaishop/list"
)

_DSP_AUTH_EXPIRED_CODES: set[int] = {401001, 401002, 401003, 402004, 402005}


def _is_dsp_auth_expired(code: Any, message: Any = None) -> bool:
    try:
        if code is not None and int(code) in _DSP_AUTH_EXPIRED_CODES:
            return True
    except (TypeError, ValueError):
        pass
    msg = str(message or "").lower()
    return any(
        kw in msg
        for kw in (
            "access token错误",
            "access_token",
            "token expired",
            "invalid token",
            "token失效",
            "授权已失效",
        )
    )


def _ensure_oauth_expired_alerted(db: Session, acc: KuaishouOAuthAccount) -> None:
    from app.services.session_guard import handle_account_expired

    handle_account_expired(
        db,
        account_kind="kuaishou_oauth",
        account_id=acc.id,
        label=acc.account_name,
        error_msg=acc.last_error or "授权令牌已过期",
        brand_id=acc.brand_id,
    )

WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _get_system_config_value(db: Session, key: str, default: Any) -> Any:
    cfg = db.scalar(select(SystemConfig).where(SystemConfig.key == key))
    if cfg is None:
        return default
    return cfg.value


def _get_debounce_recheck_sec(db: Session) -> int:
    raw = _get_system_config_value(db, "live_monitor_debounce_recheck_sec", 30)
    try:
        return max(5, min(300, int(raw)))
    except Exception:
        return 30


def is_within_monitor_window(db: Session, now_utc: datetime | None = None) -> bool:
    window = _get_system_config_value(
        db,
        "live_monitor_window",
        {"enabled": True, "start": "09:00", "end": "23:00"},
    )
    if not isinstance(window, dict) or not window.get("enabled", True):
        return True

    start_str = str(window.get("start") or "09:00").strip()
    end_str = str(window.get("end") or "23:00").strip()
    try:
        sh, sm = [int(p) for p in start_str.split(":", 1)]
        eh, em = [int(p) for p in end_str.split(":", 1)]
    except Exception:
        return True

    now = now_utc or utcnow_naive()
    aware_utc = (
        now.replace(tzinfo=timezone.utc)
        if now.tzinfo is None
        else now.astimezone(timezone.utc)
    )
    local_dt = aware_utc.astimezone(SHANGHAI_TZ)
    current_minutes = local_dt.hour * 60 + local_dt.minute
    start_minutes = sh * 60 + sm
    end_minutes = eh * 60 + em

    if start_minutes <= end_minutes:
        return start_minutes <= current_minutes <= end_minutes
    # Overnight window (e.g. 22:00 - 06:00)
    return current_minutes >= start_minutes or current_minutes <= end_minutes


def _extract_id_from_url(url_str: str) -> str | None:
    parsed = urlparse(url_str)
    path_parts = [p for p in parsed.path.split("/") if p]
    if "u" in path_parts:
        idx = path_parts.index("u")
        if idx + 1 < len(path_parts):
            return path_parts[idx + 1].strip()
    if "profile" in path_parts:
        idx = path_parts.index("profile")
        if idx + 1 < len(path_parts):
            return path_parts[idx + 1].strip()
    qs = parse_qs(parsed.query)
    for key in ("userId", "user_id", "principalId", "kuaishouId", "eid"):
        if key in qs and qs[key]:
            return qs[key][0].strip()
    if path_parts:
        return path_parts[-1].strip()
    return None


def _extract_anchor_name_from_html(html: str) -> str | None:
    for pattern in (
        r'"userName"\s*:\s*"([^"]+)"',
        r'"authorName"\s*:\s*"([^"]+)"',
        r'"user_name"\s*:\s*"([^"]+)"',
        r"<title>\s*([^<|—-]+)",
    ):
        m = re.search(pattern, html)
        if m:
            candidate = m.group(1).strip()
            if candidate and "快手直播" not in candidate and "快手" != candidate:
                return candidate[:128]
    return None


def parse_live_input(
    input_raw: str,
    *,
    anchor_name_override: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    raw = input_raw.strip()
    if not raw:
        raise ValueError("Live room input cannot be empty.")

    input_type = "kuaishou_id"
    kuaishou_id: str | None = None
    live_url: str

    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        host = parsed.netloc.lower()
        resolved_url = raw
        if "v.kuaishou.com" in host:
            input_type = "profile_url"
            own_client = http_client is None
            client = http_client or httpx.Client(timeout=10.0, follow_redirects=True)
            try:
                resp = client.get(raw, headers=WEB_HEADERS)
                resolved_url = str(resp.url)
            except Exception:
                resolved_url = raw
            finally:
                if own_client:
                    client.close()
        elif "live.kuaishou.com" in host or "/u/" in parsed.path:
            input_type = "live_url"
        else:
            input_type = "profile_url"

        kuaishou_id = _extract_id_from_url(resolved_url)
        if kuaishou_id:
            live_url = f"https://live.kuaishou.com/u/{kuaishou_id}"
        else:
            live_url = resolved_url
    else:
        # Plain Kuaishou ID / user_id
        input_type = "kuaishou_id"
        kuaishou_id = raw.lstrip("@").strip()
        live_url = f"https://live.kuaishou.com/u/{kuaishou_id}"

    resolved_anchor_name = (anchor_name_override or "").strip() or None
    if not resolved_anchor_name and kuaishou_id:
        # Best-effort public metadata lookup; never fail room creation on network errors
        own_client = http_client is None
        client = http_client or httpx.Client(timeout=6.0, follow_redirects=True)
        try:
            resp = client.get(live_url, headers=WEB_HEADERS)
            if resp.status_code == 200 and resp.text:
                resolved_anchor_name = _extract_anchor_name_from_html(resp.text)
        except Exception:
            pass
        finally:
            if own_client:
                client.close()

    if not resolved_anchor_name:
        resolved_anchor_name = kuaishou_id or raw[:64]

    user_id = kuaishou_id if (kuaishou_id and kuaishou_id.isdigit()) else kuaishou_id

    return {
        "input_raw": raw,
        "input_type": input_type,
        "kuaishou_id": kuaishou_id,
        "user_id": user_id,
        "live_url": live_url,
        "anchor_name": resolved_anchor_name[:128],
    }


def _match_dsp_item_for_room(room: LiveRoom, items: list[dict[str, Any]]) -> dict[str, Any] | None:
    targets = {
        str(v).strip()
        for v in (room.user_id, room.kuaishou_id)
        if v is not None and str(v).strip()
    }
    if not targets:
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        candidates = [
            item.get("user_id"),
            item.get("userId"),
            item.get("author_id"),
            item.get("authorId"),
            item.get("kuaishou_id"),
            item.get("kuaishouId"),
            item.get("kwaiId"),
            item.get("account_id"),
        ]
        for c in candidates:
            if c is not None and str(c).strip() in targets:
                return item
    return None


def _extract_dsp_list(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get("data")
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("live_user_info_list", "list", "user_list", "details", "items", "records"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def _collect_account_advertiser_ids(
    acc: KuaishouOAuthAccount,
    primary_adv_id: str | None = None,
    *,
    limit: int = 15,
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    candidates = [primary_adv_id, acc.primary_advertiser_id, *(acc.advertiser_ids or [])]
    for raw in candidates:
        if raw is None:
            continue
        s = str(raw).strip()
        if s and s not in seen:
            seen.add(s)
            ordered.append(s)
            if len(ordered) >= limit:
                break
    return ordered


def _resolve_oauth_account_token_and_advs(
    db: Session,
    acc: KuaishouOAuthAccount,
    *,
    http_client: httpx.Client | None = None,
    limit: int = 30,
) -> tuple[str, list[str]]:
    now = utcnow_naive()
    if (
        acc.access_token_expires_at is not None
        and acc.access_token_expires_at <= now + timedelta(minutes=10)
    ):
        try:
            acc = refresh_oauth_account(db, acc, http_client=http_client)
        except Exception:
            if acc.status == "expired":
                raise
    tok = decrypt_str(acc.encrypted_access_token)
    if not tok:
        raise ValueError(f"授权账号「{acc.account_name}」缺少 access_token")
    advs = _collect_account_advertiser_ids(acc, acc.primary_advertiser_id, limit=limit)
    return tok, advs


def resolve_kuaishou_live_eid(
    db: Session,
    user_id: str,
    *,
    anchor_name: str | None = None,
    cookie_header: str | None = None,
    http_client: httpx.Client | None = None,
) -> str | None:
    """Resolve numeric Kuaishou user_id to web eid (e.g. 3xx...) so live.kuaishou.com/u/{eid} works."""
    uid = str(user_id or "").strip()
    if not uid or not uid.isdigit():
        return None
    resolved_cookie = cookie_header if cookie_header is not None else _get_live_web_cookie(db)
    if not resolved_cookie:
        return None

    headers = {
        "User-Agent": WEB_HEADERS["User-Agent"],
        "Referer": "https://live.kuaishou.com/",
        "Cookie": resolved_cookie,
    }
    keywords = [uid]
    if anchor_name and anchor_name.strip() and anchor_name.strip() != uid:
        keywords.append(anchor_name.strip())

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=10.0)
    try:
        for kw in keywords:
            try:
                resp = client.get(
                    "https://live.kuaishou.com/live_api/search/author",
                    params={"keyword": kw, "pcursor": ""},
                    headers=headers,
                )
                if resp.status_code >= 400:
                    continue
                body = resp.json()
                items = (body.get("data") or {}).get("list") or []
                for entry in items:
                    if not isinstance(entry, dict):
                        continue
                    if str(entry.get("originUserId") or "").strip() == uid:
                        eid = str(entry.get("id") or "").strip()
                        if eid and not eid.isdigit():
                            return eid
            except Exception:
                continue
    finally:
        if own_client:
            client.close()
    return None


def resolve_kuaishou_live_eids_background(room_ids: list[int]) -> None:
    """Background task: resolve numeric user_id -> 3x eid for imported live rooms without blocking HTTP import."""
    if not room_ids:
        return
    import app.database as database_module

    db = database_module.SessionLocal()
    try:
        cookie_header = _get_live_web_cookie(db)
        if not cookie_header:
            return
        rooms = list(
            db.scalars(select(LiveRoom).where(LiveRoom.id.in_(room_ids))).all()
        )
        targets = [
            r
            for r in rooms
            if r.user_id
            and str(r.user_id).strip().isdigit()
            and re.search(r"/u/\d+$", r.live_url or "")
        ]
        if not targets:
            return
        with httpx.Client(timeout=10.0) as client:
            with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
                fut_map = {
                    pool.submit(
                        resolve_kuaishou_live_eid,
                        db,
                        str(r.user_id).strip(),
                        anchor_name=r.anchor_name,
                        cookie_header=cookie_header,
                        http_client=client,
                    ): r
                    for r in targets
                }
                dirty = False
                for fut, room in fut_map.items():
                    try:
                        eid = fut.result()
                    except Exception:
                        eid = None
                    if eid:
                        room.kuaishou_id = eid
                        room.live_url = f"https://live.kuaishou.com/u/{eid}"
                        dirty = True
                if dirty:
                    db.commit()
    finally:
        db.close()


def _query_dsp_adv_endpoints_with_auth_flag(
    client: httpx.Client,
    access_token: str,
    adv: str | None,
) -> tuple[list[dict[str, Any]], bool, list[str], bool]:
    headers = {
        "Access-Token": access_token,
        "Content-Type": "application/json",
    }
    adv_payload: dict[str, Any] = {}
    adv_str = str(adv).strip() if adv is not None and str(adv).strip() else None
    if adv_str:
        adv_payload["advertiser_id"] = int(adv_str) if adv_str.isdigit() else adv_str

    items: list[dict[str, Any]] = []
    any_ok = False
    errs: list[str] = []
    auth_expired = False
    for url, req_json in (
        (DSP_LIVE_USERINFO_URL, dict(adv_payload)),
        (DSP_LIVE_KUAISHOP_URL, {**adv_payload, "page_num": 1, "page_size": 20}),
    ):
        try:
            resp = client.post(url, headers=headers, json=req_json)
            if resp.status_code in (401, 403):
                auth_expired = True
                errs.append(f"{url} HTTP {resp.status_code}")
                continue
            if resp.status_code >= 400:
                errs.append(f"{url} HTTP {resp.status_code}")
                continue
            body = resp.json()
            if not isinstance(body, dict):
                errs.append(f"{url} invalid JSON structure")
                continue
            code = body.get("code")
            if code == 401000:
                continue
            if code != 0:
                msg = body.get("message")
                if _is_dsp_auth_expired(code, msg):
                    auth_expired = True
                errs.append(f"{url} code={code} msg={msg}")
                continue
            any_ok = True
            for it in _extract_dsp_list(body):
                if adv_str and "_advertiser_id" not in it:
                    entry = dict(it)
                    entry["_advertiser_id"] = adv_str
                    items.append(entry)
                else:
                    items.append(it)
        except Exception as exc:
            errs.append(f"{url} error: {type(exc).__name__}")
    return items, any_ok, errs, auth_expired


def _query_dsp_adv_endpoints(
    client: httpx.Client,
    access_token: str,
    adv: str | None,
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    items, any_ok, errs, _auth_expired = _query_dsp_adv_endpoints_with_auth_flag(
        client, access_token, adv
    )
    return items, any_ok, errs


def probe_dsp_authorized_batch(
    db: Session,
    rooms: list[LiveRoom],
    *,
    http_client: httpx.Client | None = None,
) -> dict[int, tuple[str, str, dict[str, Any]]]:
    """Query both DSP official live userInfo endpoints with brand isolation, per-account pause on expiry, and two-wave concurrent dispatch."""
    results: dict[int, tuple[str, str, dict[str, Any]]] = {}
    if not rooms:
        return results

    grouped: dict[int | None, list[LiveRoom]] = {}
    for r in rooms:
        bid = getattr(r, "brand_id", None)
        grouped.setdefault(bid, []).append(r)

    has_any_oauth_account = (
        db.scalar(select(KuaishouOAuthAccount.id).limit(1)) is not None
    )
    live_web_cookie = _get_live_web_cookie(db)
    now = utcnow_naive()

    own_client = http_client is None
    client = http_client or httpx.Client(
        timeout=12.0,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )
    try:
        for brand_id, brand_rooms in grouped.items():
            # (acc_obj_or_None, access_token, adv_candidates)
            account_batches: list[tuple[KuaishouOAuthAccount | None, str, list[str | None]]] = []
            expired_acc_map: dict[int, KuaishouOAuthAccount] = {}
            account_errors: list[str] = []

            if brand_id is not None:
                accs = list(
                    db.scalars(
                        select(KuaishouOAuthAccount)
                        .where(KuaishouOAuthAccount.brand_id == brand_id)
                        .order_by(KuaishouOAuthAccount.id.asc())
                    ).all()
                )
            else:
                accs = list(
                    db.scalars(
                        select(KuaishouOAuthAccount).order_by(KuaishouOAuthAccount.id.asc())
                    ).all()
                )

            if accs:
                for acc in accs:
                    if acc.status == "expired":
                        expired_acc_map[acc.id] = acc
                        continue
                    if (
                        acc.refresh_token_expires_at is not None
                        and acc.refresh_token_expires_at <= now
                    ):
                        acc.status = "expired"
                        acc.last_error = "refresh_token 已过期，请重新使用 auth_code 授权"
                        db.commit()
                        _ensure_oauth_expired_alerted(db, acc)
                        expired_acc_map[acc.id] = acc
                        continue
                    try:
                        tok, advs = _resolve_oauth_account_token_and_advs(
                            db, acc, http_client=http_client, limit=30
                        )
                        account_batches.append((acc, tok, list(advs) if advs else [None]))
                    except Exception as exc:
                        if acc.status == "expired":
                            expired_acc_map[acc.id] = acc
                        else:
                            account_errors.append(f"{acc.account_name}: {exc}")
            elif brand_id is not None and has_any_oauth_account:
                for r in brand_rooms:
                    results[r.id] = (
                        "check_error",
                        "dsp_authorized",
                        {"error": "当前品牌尚未绑定有效的磁力金牛授权账户"},
                    )
                continue
            else:
                try:
                    access_token, primary_adv_id = get_valid_access_token_for_brand(
                        db, brand_id=brand_id, http_client=http_client
                    )
                    advs_fallback: list[str | None] = (
                        [str(primary_adv_id).strip()]
                        if primary_adv_id and str(primary_adv_id).strip()
                        else [None]
                    )
                    account_batches.append((None, access_token, advs_fallback))
                except Exception:
                    for r in brand_rooms:
                        results[r.id] = (
                            "check_error",
                            "dsp_authorized",
                            {"error": "DSP access_token unavailable"},
                        )
                    continue

            # Immediately pause rooms bound to already-expired OAuth accounts (zero DSP calls)
            query_rooms: list[LiveRoom] = []
            for r in brand_rooms:
                bound_acc_id = getattr(r, "oauth_account_id", None)
                if bound_acc_id is not None and bound_acc_id in expired_acc_map:
                    exp_acc = expired_acc_map[bound_acc_id]
                    _ensure_oauth_expired_alerted(db, exp_acc)
                    results[r.id] = (
                        "paused_auth",
                        "dsp_authorized",
                        {
                            "error": f"所属授权账号「{exp_acc.account_name}」令牌已过期，已暂停监控，恢复授权后自动继续",
                            "oauth_account_id": exp_acc.id,
                            "oauth_account_name": exp_acc.account_name,
                        },
                    )
                else:
                    query_rooms.append(r)

            if not query_rooms:
                continue

            if not account_batches:
                if expired_acc_map:
                    for exp_acc in expired_acc_map.values():
                        _ensure_oauth_expired_alerted(db, exp_acc)
                    exp_names = "、".join(a.account_name for a in expired_acc_map.values())
                    for r in query_rooms:
                        results[r.id] = (
                            "paused_auth",
                            "dsp_authorized",
                            {
                                "error": f"授权账号（{exp_names}）令牌已过期，已暂停监控，恢复授权后自动继续",
                                "expired_account_ids": list(expired_acc_map.keys()),
                            },
                        )
                else:
                    err_msg = "; ".join(account_errors) or "DSP access_token unavailable"
                    for r in query_rooms:
                        results[r.id] = (
                            "check_error",
                            "dsp_authorized",
                            {"error": err_msg[:1000]},
                        )
                continue

            combined_items: list[dict[str, Any]] = []
            errors: list[str] = list(account_errors)
            any_endpoint_succeeded = False
            acc_obj_by_id: dict[int, KuaishouOAuthAccount] = {
                acc.id: acc for acc, _tok, _advs in account_batches if acc is not None
            }
            auth_failed_advs_by_acc: dict[int, list[str | None]] = {}

            def _tag_items(raw_list: list[dict[str, Any]], oauth_acc_id: int | None) -> None:
                for it in raw_list:
                    if oauth_acc_id is not None and "_oauth_account_id" not in it:
                        it["_oauth_account_id"] = oauth_acc_id
                    combined_items.append(it)

            if not own_client:
                for acc_obj, access_token, adv_candidates in account_batches:
                    acc_id_val = acc_obj.id if acc_obj is not None else None
                    if all(
                        _match_dsp_item_for_room(r, combined_items) is not None
                        for r in query_rooms
                    ):
                        break
                    for adv in adv_candidates:
                        if all(
                            _match_dsp_item_for_room(r, combined_items) is not None
                            for r in query_rooms
                        ):
                            break
                        items, ok, errs, auth_exp = _query_dsp_adv_endpoints_with_auth_flag(
                            client, access_token, adv
                        )
                        if ok:
                            any_endpoint_succeeded = True
                        _tag_items(items, acc_id_val)
                        errors.extend(errs)
                        if auth_exp and acc_id_val is not None:
                            auth_failed_advs_by_acc.setdefault(acc_id_val, []).append(adv)
            else:
                with _CACHE_LOCK:
                    hinted_advs = {
                        _ROOM_ADV_HINT[k]
                        for r in query_rooms
                        for k in (
                            str(r.user_id or "").strip(),
                            str(r.kuaishou_id or "").strip(),
                        )
                        if k and k in _ROOM_ADV_HINT
                    }

                wave1: list[tuple[int | None, str, str | None]] = []
                wave2: list[tuple[int | None, str, str | None]] = []
                seen_pairs: set[tuple[int | None, str, str | None]] = set()
                for acc_obj, access_token, adv_candidates in account_batches:
                    acc_id_val = acc_obj.id if acc_obj is not None else None
                    for idx_adv, adv in enumerate(adv_candidates):
                        pair = (acc_id_val, access_token, adv)
                        if pair in seen_pairs:
                            continue
                        seen_pairs.add(pair)
                        if idx_adv == 0 or (adv is not None and str(adv).strip() in hinted_advs):
                            wave1.append(pair)
                        else:
                            wave2.append(pair)

                def _run_pair(
                    pair: tuple[int | None, str, str | None],
                ) -> tuple[int | None, str | None, list[dict[str, Any]], bool, list[str], bool]:
                    aid, tok, adv = pair
                    items, ok, errs, auth_exp = _query_dsp_adv_endpoints_with_auth_flag(
                        client, tok, adv
                    )
                    return aid, adv, items, ok, errs, auth_exp

                if wave1:
                    with ThreadPoolExecutor(max_workers=min(12, len(wave1))) as pool:
                        for aid, adv, items, ok, errs, auth_exp in pool.map(_run_pair, wave1):
                            if ok:
                                any_endpoint_succeeded = True
                            _tag_items(items, aid)
                            errors.extend(errs)
                            if auth_exp and aid is not None:
                                auth_failed_advs_by_acc.setdefault(aid, []).append(adv)

                all_matched = all(
                    _match_dsp_item_for_room(r, combined_items) is not None
                    for r in query_rooms
                )
                if not all_matched and wave2:
                    with ThreadPoolExecutor(max_workers=min(16, len(wave2))) as pool:
                        for aid, adv, items, ok, errs, auth_exp in pool.map(_run_pair, wave2):
                            if ok:
                                any_endpoint_succeeded = True
                            _tag_items(items, aid)
                            errors.extend(errs)
                            if auth_exp and aid is not None:
                                auth_failed_advs_by_acc.setdefault(aid, []).append(adv)

            # Inline refresh + retry on main thread if any account hit runtime auth error (e.g. 402004)
            for aid, failed_advs in auth_failed_advs_by_acc.items():
                acc_obj = acc_obj_by_id.get(aid)
                if acc_obj is None:
                    continue
                try:
                    refreshed_acc = refresh_oauth_account(db, acc_obj, http_client=client)
                    fresh_tok = decrypt_str(refreshed_acc.encrypted_access_token)
                    for adv in failed_advs:
                        items, ok, errs, _ = _query_dsp_adv_endpoints_with_auth_flag(
                            client, fresh_tok, adv
                        )
                        if ok:
                            any_endpoint_succeeded = True
                        _tag_items(items, aid)
                        errors.extend(errs)
                except Exception:
                    if acc_obj.status == "expired":
                        expired_acc_map[acc_obj.id] = acc_obj

            for r in query_rooms:
                matched = _match_dsp_item_for_room(r, combined_items)
                if matched is None:
                    bound_acc_id = getattr(r, "oauth_account_id", None)
                    if bound_acc_id is not None and bound_acc_id in expired_acc_map:
                        exp_acc = expired_acc_map[bound_acc_id]
                        _ensure_oauth_expired_alerted(db, exp_acc)
                        results[r.id] = (
                            "paused_auth",
                            "dsp_authorized",
                            {
                                "error": f"所属授权账号「{exp_acc.account_name}」令牌已过期，已暂停监控，恢复授权后自动继续",
                                "oauth_account_id": exp_acc.id,
                                "oauth_account_name": exp_acc.account_name,
                            },
                        )
                    elif bound_acc_id is None and expired_acc_map:
                        for exp_acc in expired_acc_map.values():
                            _ensure_oauth_expired_alerted(db, exp_acc)
                        exp_names = "、".join(a.account_name for a in expired_acc_map.values())
                        results[r.id] = (
                            "paused_auth",
                            "dsp_authorized",
                            {
                                "error": f"当前品牌存在已过期授权账号（{exp_names}），暂无法确认该直播间归属，已暂停监控，恢复授权后自动继续",
                                "expired_account_ids": list(expired_acc_map.keys()),
                            },
                        )
                    elif not any_endpoint_succeeded:
                        results[r.id] = (
                            "check_error",
                            "dsp_authorized",
                            {"error": ("; ".join(errors) or "DSP live query failed")[:1000]},
                        )
                    elif errors:
                        results[r.id] = (
                            "check_error",
                            "dsp_authorized",
                            {"error": "; ".join(errors)[:1000]},
                        )
                    else:
                        results[r.id] = (
                            "offline",
                            "dsp_authorized",
                            {"matched": False},
                        )
                    continue

                matched_oauth_acc_id = matched.get("_oauth_account_id")
                if (
                    matched_oauth_acc_id is not None
                    and getattr(r, "oauth_account_id", None) != matched_oauth_acc_id
                ):
                    r.oauth_account_id = int(matched_oauth_acc_id)

                matched_adv = matched.get("_advertiser_id")
                if matched_adv:
                    seed_room_adv_hint(r.user_id, str(matched_adv))
                    seed_room_adv_hint(r.kuaishou_id, str(matched_adv))

                living_status = matched.get("living_status")
                if living_status is None:
                    living_status = matched.get("livingStatus")
                is_live = matched.get("living") is True
                if not is_live and living_status is not None:
                    try:
                        is_live = int(living_status) == 3
                    except Exception:
                        is_live = False

                anchor = matched.get("user_name") or matched.get("userName")
                if anchor and isinstance(anchor, str) and anchor.strip():
                    r.anchor_name = anchor.strip()[:128]
                avatar = (
                    matched.get("head_url")
                    or matched.get("headUrl")
                    or matched.get("avatar_url")
                    or matched.get("avatarUrl")
                )
                if avatar and isinstance(avatar, str) and avatar.strip():
                    r.avatar_url = avatar.strip()[:500]

                if (
                    live_web_cookie
                    and r.user_id
                    and str(r.user_id).strip().isdigit()
                    and re.search(r"/u/\d+$", r.live_url or "")
                ):
                    eid = resolve_kuaishou_live_eid(
                        db,
                        str(r.user_id).strip(),
                        anchor_name=r.anchor_name,
                        cookie_header=live_web_cookie,
                        http_client=client,
                    )
                    if eid:
                        r.kuaishou_id = eid
                        r.live_url = f"https://live.kuaishou.com/u/{eid}"

                results[r.id] = (
                    "live" if is_live else "offline",
                    "dsp_authorized",
                    {"living_status": living_status, "living": is_live},
                )
    finally:
        if own_client:
            client.close()

    return results


def list_dsp_authorized_talents(
    db: Session,
    *,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    force_refresh: bool = False,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    cache_key = (brand_id, oauth_account_id)
    can_use_cache = (
        http_client is None and httpx.Client is _ORIGINAL_HTTPX_CLIENT
    )

    def _compute_monitored_ids(mon_brand_id: int | None) -> set[str]:
        room_stmt = select(LiveRoom)
        if mon_brand_id is not None:
            room_stmt = room_stmt.where(LiveRoom.brand_id == mon_brand_id)
        monitored_ids: set[str] = set()
        for r in db.scalars(room_stmt).all():
            if r.user_id and str(r.user_id).strip():
                monitored_ids.add(str(r.user_id).strip())
            if r.kuaishou_id and str(r.kuaishou_id).strip():
                monitored_ids.add(str(r.kuaishou_id).strip())
        return monitored_ids

    if can_use_cache and not force_refresh:
        with _CACHE_LOCK:
            cached = _DSP_TALENTS_CACHE.get(cache_key)
            if cached is not None and (time.monotonic() - cached[0]) < _DSP_TALENTS_CACHE_TTL_SEC:
                cached_items = copy.deepcopy(cached[1])
            else:
                cached_items = None
        if cached_items is not None:
            monitored_ids = _compute_monitored_ids(brand_id)
            for item in cached_items:
                item["already_monitored"] = item["user_id"] in monitored_ids
            cached_items.sort(
                key=lambda x: (not x["living"], x["already_monitored"], x["user_id"])
            )
            return cached_items

    brand_name_map = {
        b.id: b.name for b in db.scalars(select(Brand)).all()
    }
    account_tasks: list[tuple[int | None, str | None, int | None, str | None, str, str]] = []
    monitored_brand_id: int | None = brand_id

    if oauth_account_id is not None:
        acc = get_active(db, KuaishouOAuthAccount, oauth_account_id)
        if acc is None:
            raise ValueError("快手授权账户不存在")
        if acc.status == "expired":
            raise ValueError("快手授权账户已过期，请重新授权")
        if brand_id is not None and acc.brand_id != brand_id:
            raise ValueError("授权账户与指定品牌不匹配")
        tok, advs = _resolve_oauth_account_token_and_advs(
            db, acc, http_client=http_client, limit=30
        )
        for adv_id in advs:
            account_tasks.append(
                (acc.brand_id, brand_name_map.get(acc.brand_id) if acc.brand_id is not None else None, acc.id, acc.account_name, tok, adv_id)
            )
        monitored_brand_id = brand_id if brand_id is not None else acc.brand_id
    elif brand_id is not None:
        accs = list(
            db.scalars(
                select(KuaishouOAuthAccount)
                .where(
                    KuaishouOAuthAccount.brand_id == brand_id,
                    KuaishouOAuthAccount.status != "expired",
                )
                .order_by(KuaishouOAuthAccount.id.asc())
            ).all()
        )
        if accs:
            for acc in accs:
                try:
                    tok, advs = _resolve_oauth_account_token_and_advs(
                        db, acc, http_client=http_client, limit=30
                    )
                    for adv_id in advs:
                        account_tasks.append(
                            (acc.brand_id, brand_name_map.get(acc.brand_id) if acc.brand_id is not None else None, acc.id, acc.account_name, tok, adv_id)
                        )
                except Exception:
                    continue
        else:
            has_any_oauth = (
                db.scalar(select(KuaishouOAuthAccount.id).limit(1)) is not None
            )
            if has_any_oauth:
                raise ValueError("当前品牌尚未绑定有效的磁力金牛授权账户")
            access_token, adv_id = get_valid_access_token(db, http_client=http_client)
            if adv_id and str(adv_id).strip():
                account_tasks.append(
                    (brand_id, brand_name_map.get(brand_id), None, None, access_token, str(adv_id).strip())
                )
        monitored_brand_id = brand_id
    else:
        accs = list(
            db.scalars(
                select(KuaishouOAuthAccount)
                .where(KuaishouOAuthAccount.status != "expired")
                .order_by(KuaishouOAuthAccount.id.asc())
            ).all()
        )
        if accs:
            for acc in accs:
                try:
                    tok, advs = _resolve_oauth_account_token_and_advs(
                        db, acc, http_client=http_client, limit=30
                    )
                    for adv_id in advs:
                        account_tasks.append(
                            (acc.brand_id, brand_name_map.get(acc.brand_id) if acc.brand_id is not None else None, acc.id, acc.account_name, tok, adv_id)
                        )
                except Exception:
                    continue
            monitored_brand_id = None
        else:
            access_token, adv_id = get_valid_access_token(db, http_client=http_client)
            if adv_id and str(adv_id).strip():
                account_tasks.append((None, None, None, None, access_token, str(adv_id).strip()))
            monitored_brand_id = None

    def _query_one_advertiser(
        client: httpx.Client,
        acc_brand_id: int | None,
        acc_brand_name: str | None,
        acc_oauth_id: int | None,
        oauth_account_name: str | None,
        access_token: str,
        adv_id: str,
    ) -> tuple[list[dict[str, Any]], bool, list[str]]:
        headers = {
            "Access-Token": access_token,
            "Content-Type": "application/json",
        }
        adv_val: int | str = int(adv_id) if adv_id.isdigit() else adv_id
        items: list[dict[str, Any]] = []
        ok = False
        errs: list[str] = []
        for url, payload in (
            (DSP_LIVE_USERINFO_URL, {"advertiser_id": adv_val}),
            (
                DSP_LIVE_KUAISHOP_URL,
                {"advertiser_id": adv_val, "page_num": 1, "page_size": 20},
            ),
        ):
            try:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    errs.append(f"HTTP {resp.status_code}")
                    continue
                try:
                    body = resp.json()
                except Exception:
                    errs.append("Invalid JSON response")
                    continue
                if not isinstance(body, dict):
                    errs.append("Unexpected JSON structure")
                    continue
                code = body.get("code")
                if code == 401000:
                    continue
                if code != 0:
                    msg = str(body.get("message") or "unknown error")[:120]
                    errs.append(f"code={code}: {msg}")
                    continue
                ok = True
                for item in _extract_dsp_list(body):
                    entry = dict(item)
                    entry["_advertiser_id"] = str(adv_id)
                    entry["_oauth_account_id"] = acc_oauth_id
                    entry["_oauth_account_name"] = oauth_account_name
                    entry["_brand_id"] = acc_brand_id
                    entry["_brand_name"] = acc_brand_name
                    items.append(entry)
            except Exception as exc:
                errs.append(type(exc).__name__)
        return items, ok, errs

    raw_items: list[dict[str, Any]] = []
    any_succeeded = False
    errors: list[str] = []

    if account_tasks:
        if http_client is not None:
            for b_id, b_name, o_id, acc_name, tok, adv_id in account_tasks:
                items, ok, errs = _query_one_advertiser(http_client, b_id, b_name, o_id, acc_name, tok, adv_id)
                if ok:
                    any_succeeded = True
                raw_items.extend(items)
                errors.extend(errs)
        else:
            limits = httpx.Limits(max_connections=32, max_keepalive_connections=16)
            with httpx.Client(timeout=12.0, limits=limits) as shared_client:
                with ThreadPoolExecutor(max_workers=16) as pool:
                    futures = [
                        pool.submit(_query_one_advertiser, shared_client, b_id, b_name, o_id, acc_name, tok, adv_id)
                        for b_id, b_name, o_id, acc_name, tok, adv_id in account_tasks
                    ]
                    for fut in futures:
                        items, ok, errs = fut.result()
                        if ok:
                            any_succeeded = True
                        raw_items.extend(items)
                        errors.extend(errs)

    if not any_succeeded and errors:
        raise RuntimeError("; ".join(errors)[:500])

    dedup: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        raw_uid = (
            item.get("user_id")
            or item.get("userId")
            or item.get("author_id")
            or item.get("authorId")
            or item.get("kuaishou_id")
            or item.get("kuaishouId")
        )
        if raw_uid is None or not str(raw_uid).strip():
            continue
        uid = str(raw_uid).strip()

        raw_name = (
            item.get("user_name")
            or item.get("userName")
            or item.get("author_name")
            or item.get("authorName")
            or item.get("nick_name")
            or item.get("nickName")
        )
        user_name = (
            str(raw_name).strip()[:128]
            if raw_name is not None and str(raw_name).strip()
            else uid[:128]
        )

        raw_avatar = (
            item.get("head_url")
            or item.get("headUrl")
            or item.get("avatar_url")
            or item.get("avatarUrl")
        )
        avatar_url = (
            str(raw_avatar).strip()[:500]
            if raw_avatar is not None and str(raw_avatar).strip()
            else None
        )

        raw_ls = (
            item.get("living_status")
            if item.get("living_status") is not None
            else item.get("livingStatus")
        )
        living_status: int | None = None
        if raw_ls is not None:
            try:
                living_status = int(raw_ls)
            except Exception:
                living_status = None

        living = bool(item.get("living") is True or (living_status == 3))

        raw_fans = (
            item.get("fans_count")
            if item.get("fans_count") is not None
            else item.get("fansCount")
        )
        fans_count: int | None = None
        if raw_fans is not None:
            try:
                fans_count = int(raw_fans)
            except Exception:
                fans_count = None

        raw_auth_type = (
            item.get("auth_type")
            if item.get("auth_type") is not None
            else item.get("authType")
        )
        auth_type: int | None = None
        if raw_auth_type is not None:
            try:
                auth_type = int(raw_auth_type)
            except Exception:
                auth_type = None

        adv_id_val = item.get("_advertiser_id")
        oauth_acc_id_val = item.get("_oauth_account_id")
        oauth_acc_name = item.get("_oauth_account_name")
        item_brand_id = item.get("_brand_id")
        item_brand_name = item.get("_brand_name")

        if adv_id_val:
            seed_room_adv_hint(uid, str(adv_id_val))

        if uid not in dedup:
            dedup[uid] = {
                "user_id": uid,
                "user_name": user_name,
                "avatar_url": avatar_url,
                "living": living,
                "living_status": living_status,
                "fans_count": fans_count,
                "auth_type": auth_type,
                "advertiser_id": adv_id_val,
                "oauth_account_id": oauth_acc_id_val,
                "oauth_account_name": oauth_acc_name,
                "brand_id": item_brand_id,
                "brand_name": item_brand_name,
                "already_monitored": False,
            }
        else:
            existing = dedup[uid]
            if living and not existing["living"]:
                existing["living"] = True
            if living_status is not None and (
                existing["living_status"] is None or living_status == 3
            ):
                existing["living_status"] = living_status
            if (
                user_name
                and user_name != uid
                and (not existing["user_name"] or existing["user_name"] == uid)
            ):
                existing["user_name"] = user_name
            if avatar_url and not existing["avatar_url"]:
                existing["avatar_url"] = avatar_url
            if fans_count is not None and existing["fans_count"] is None:
                existing["fans_count"] = fans_count
            if auth_type is not None and existing["auth_type"] is None:
                existing["auth_type"] = auth_type
            if adv_id_val and not existing["advertiser_id"]:
                existing["advertiser_id"] = adv_id_val
            if oauth_acc_id_val is not None and existing.get("oauth_account_id") is None:
                existing["oauth_account_id"] = oauth_acc_id_val
            if item_brand_id is not None and existing["brand_id"] is None:
                existing["brand_id"] = item_brand_id
                existing["brand_name"] = item_brand_name
            if oauth_acc_name:
                prev = existing.get("oauth_account_name")
                if not prev:
                    existing["oauth_account_name"] = oauth_acc_name
                elif oauth_acc_name not in prev.split(" / "):
                    existing["oauth_account_name"] = f"{prev} / {oauth_acc_name}"

    result = list(dedup.values())
    if can_use_cache:
        with _CACHE_LOCK:
            _DSP_TALENTS_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(result))

    monitored_ids = _compute_monitored_ids(monitored_brand_id)
    for item in result:
        item["already_monitored"] = item["user_id"] in monitored_ids

    result.sort(
        key=lambda x: (not x["living"], x["already_monitored"], x["user_id"])
    )
    return result


def _parse_web_live_status(html: str) -> tuple[str, dict[str, Any]]:
    """Inspect Kuaishou Web HTML for live status or anti-bot block."""
    lower = html.lower()
    anti_bot_markers = (
        "captcha",
        "waf",
        "验证",
        "滑块",
        "security-check",
        "__verify",
    )
    if len(html) < 500 or any(marker in lower for marker in anti_bot_markers):
        if "islive" not in lower and "livestream" not in lower and "livingstatus" not in lower:
            raise RuntimeError("Kuaishou Web anti-bot or verification page encountered")

    # Try parsing embedded JSON state
    for pattern in (
        r'"isLive"\s*:\s*(true|false)',
        r'"living"\s*:\s*(true|false)',
    ):
        m = re.search(pattern, html, re.IGNORECASE)
        if m:
            is_live = m.group(1).lower() == "true"
            return ("live" if is_live else "offline"), {"matched_pattern": pattern}

    m_status = re.search(r'"livingStatus"\s*:\s*(\d+)', html)
    if m_status:
        val = int(m_status.group(1))
        return ("live" if val == 3 else "offline"), {"livingStatus": val}

    if '"playUrl"' in html or '"hlsPlayUrl"' in html or '"liveStreamId"' in html:
        return "live", {"matched_stream_url": True}

    if "__INITIAL_STATE__" in html or "live.kuaishou.com" in html:
        return "offline", {"parsed_state": True}

    raise RuntimeError("Unable to determine live status from Kuaishou Web HTML")


def _get_live_web_cookie(db: Session) -> str | None:
    return None


def probe_public_web_room(
    db: Session,
    room: LiveRoom,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[str, str, dict[str, Any]]:
    target_uid = str(room.user_id or room.kuaishou_id or "").strip()

    if room.sandbase_only:
        if not target_uid:
            return "check_error", "sandbase", {"error": "Missing user_id for SandBase query"}
        try:
            info = fetch_user_live_info(db, target_uid, http_client=http_client)
            if info.get("anchor_name"):
                room.anchor_name = str(info["anchor_name"])[:128]
            if info.get("avatar_url"):
                room.avatar_url = str(info["avatar_url"])[:500]
            return (
                "live" if info["is_live"] else "offline",
                "sandbase",
                {"is_live": info["is_live"]},
            )
        except Exception as exc:
            return "check_error", "sandbase", {"error": str(exc)}

    headers = dict(WEB_HEADERS)
    headers["Referer"] = "https://live.kuaishou.com/"
    cookie_header = _get_live_web_cookie(db)
    if cookie_header:
        headers["Cookie"] = cookie_header

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=12.0, follow_redirects=True)
    web_error: str | None = None
    try:
        # Step A: Profile Public API for non-numeric target_uid
        if target_uid and not target_uid.isdigit():
            try:
                prof_resp = client.get(
                    f"https://live.kuaishou.com/live_api/profile/public?principalId={target_uid}",
                    headers=headers,
                )
                if prof_resp.status_code == 200:
                    prof_body = prof_resp.json()
                    live_data = (
                        (prof_body.get("data") or {}).get("live")
                        if isinstance(prof_body, dict)
                        else None
                    )
                    if isinstance(live_data, dict):
                        author = live_data.get("author")
                        if not isinstance(author, dict):
                            author = {}
                        play_urls = live_data.get("playUrls")
                        living_val = (
                            live_data.get("living")
                            if "living" in live_data
                            else live_data.get("isLive")
                        )
                        raw_author_name = author.get("name")
                        has_author_name = bool(
                            isinstance(raw_author_name, str) and raw_author_name.strip()
                        )
                        has_play_urls = isinstance(play_urls, list) and len(play_urls) > 0
                        has_living = living_val is not None
                        if has_author_name or has_play_urls or has_living:
                            if isinstance(living_val, bool):
                                is_live = living_val
                            elif has_play_urls:
                                is_live = True
                            else:
                                is_live = bool(live_data.get("liveStreamId"))

                            if has_author_name:
                                room.anchor_name = raw_author_name.strip()[:128]
                            avatar_val = author.get("avatar") or author.get("headUrl")
                            if isinstance(avatar_val, str) and avatar_val.strip():
                                room.avatar_url = avatar_val.strip()[:500]
                            return (
                                "live" if is_live else "offline",
                                "public_web",
                                {"profile_public": True, "living": is_live},
                            )
            except Exception:
                pass

        # Step B: Existing HTML Page Probe
        resp = client.get(room.live_url, headers=headers)
        if resp.status_code in (403, 429) or resp.status_code >= 500:
            web_error = f"HTTP {resp.status_code}"
        elif resp.status_code >= 400:
            web_error = f"HTTP {resp.status_code}"
        else:
            status_val, detail = _parse_web_live_status(resp.text)
            anchor = _extract_anchor_name_from_html(resp.text)
            if anchor and (not room.anchor_name or room.anchor_name == room.kuaishou_id):
                room.anchor_name = anchor
            return status_val, "public_web", detail
    except Exception as exc:
        web_error = str(exc)
    finally:
        if own_client:
            client.close()

    # Fallback to SandBase if enabled and configured
    if room.sandbase_fallback_enabled and target_uid and get_sandbase_api_key(db):
        try:
            info = fetch_user_live_info(db, target_uid, http_client=http_client)
            if info.get("anchor_name"):
                room.anchor_name = str(info["anchor_name"])[:128]
            if info.get("avatar_url"):
                room.avatar_url = str(info["avatar_url"])[:500]
            return (
                "live" if info["is_live"] else "offline",
                "sandbase_fallback",
                {"web_error": web_error, "is_live": info["is_live"]},
            )
        except Exception as sb_exc:
            return (
                "check_error",
                "sandbase_fallback",
                {"error": f"web={web_error}; sandbase={sb_exc}"},
            )

    return "check_error", "public_web", {"error": web_error or "Web probe failed"}


_ORIGINAL_PROBE_PUBLIC_WEB_ROOM = probe_public_web_room


def _probe_public_web_room_http(
    *,
    live_url: str,
    target_uid: str,
    kuaishou_id: str | None,
    anchor_name: str,
    sandbase_only: bool,
    sandbase_fallback_enabled: bool,
    cookie_header: str | None,
    sandbase_key: str | None,
    client: httpx.Client,
    sandbase_base_url: str | None = None,
    sandbase_client: httpx.Client | None = None,
) -> tuple[str, str, dict[str, Any], str | None, str | None]:
    """Thread-safe DB-free HTTP probe for a single public_web room."""
    new_anchor: str | None = None
    new_avatar: str | None = None

    def _sb_live_info(uid: str) -> dict[str, Any]:
        if not sandbase_key:
            raise ValueError("SandBase API Key 尚未配置或全部额度已耗尽")
        sb_http = sandbase_client or client
        resp = sb_http.post(
            build_sandbase_endpoint(SANDBASE_USER_LIVE_INFO_PATH, sandbase_base_url),
            headers={
                "Authorization": f"Bearer {sandbase_key}",
                "Content-Type": "application/json",
            },
            json={"user_id": uid},
        )
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}")
        body = resp.json()
        outputs = body.get("outputs")
        if isinstance(outputs, list) and outputs:
            first = outputs[0] if isinstance(outputs[0], dict) else {}
            data_node = first.get("data") if isinstance(first.get("data"), dict) else first
        else:
            data_node = body.get("data")
        if not isinstance(data_node, dict):
            raise ValueError("SandBase user-live-info invalid data")
        dyn = data_node.get("dynamicIconV2")
        if not isinstance(dyn, dict) or "isLive" not in dyn:
            raise ValueError("SandBase user-live-info missing isLive")
        uinfo = data_node.get("userInfo") or data_node.get("userProfile") or {}
        return {
            "is_live": bool(dyn.get("isLive")),
            "anchor_name": uinfo.get("name") or uinfo.get("userName") or data_node.get("userName"),
            "avatar_url": uinfo.get("headUrl") or uinfo.get("avatar") or data_node.get("headUrl"),
        }

    if sandbase_only:
        if not target_uid:
            return "check_error", "sandbase", {"error": "Missing user_id for SandBase query"}, None, None
        try:
            info = _sb_live_info(target_uid)
            if info.get("anchor_name"):
                new_anchor = str(info["anchor_name"])[:128]
            if info.get("avatar_url"):
                new_avatar = str(info["avatar_url"])[:500]
            return ("live" if info["is_live"] else "offline"), "sandbase", {"is_live": info["is_live"]}, new_anchor, new_avatar
        except Exception as exc:
            return "check_error", "sandbase", {"error": str(exc)}, None, None

    headers = dict(WEB_HEADERS)
    headers["Referer"] = "https://live.kuaishou.com/"
    if cookie_header:
        headers["Cookie"] = cookie_header

    web_error: str | None = None
    try:
        if target_uid and not target_uid.isdigit():
            try:
                prof_resp = client.get(
                    f"https://live.kuaishou.com/live_api/profile/public?principalId={target_uid}",
                    headers=headers,
                )
                if prof_resp.status_code == 200:
                    prof_body = prof_resp.json()
                    live_data = (
                        (prof_body.get("data") or {}).get("live")
                        if isinstance(prof_body, dict)
                        else None
                    )
                    if isinstance(live_data, dict):
                        author = live_data.get("author")
                        if not isinstance(author, dict):
                            author = {}
                        play_urls = live_data.get("playUrls")
                        living_val = (
                            live_data.get("living")
                            if "living" in live_data
                            else live_data.get("isLive")
                        )
                        raw_author_name = author.get("name")
                        has_author_name = bool(isinstance(raw_author_name, str) and raw_author_name.strip())
                        has_play_urls = isinstance(play_urls, list) and len(play_urls) > 0
                        has_living = living_val is not None
                        if has_author_name or has_play_urls or has_living:
                            if isinstance(living_val, bool):
                                is_live = living_val
                            elif has_play_urls:
                                is_live = True
                            else:
                                is_live = bool(live_data.get("liveStreamId"))
                            if has_author_name:
                                new_anchor = raw_author_name.strip()[:128]
                            avatar_val = author.get("avatar") or author.get("headUrl")
                            if isinstance(avatar_val, str) and avatar_val.strip():
                                new_avatar = avatar_val.strip()[:500]
                            return (
                                ("live" if is_live else "offline"),
                                "public_web",
                                {"profile_public": True, "living": is_live},
                                new_anchor,
                                new_avatar,
                            )
            except Exception:
                pass

        resp = client.get(live_url, headers=headers)
        if resp.status_code >= 400:
            web_error = f"HTTP {resp.status_code}"
        else:
            status_val, detail = _parse_web_live_status(resp.text)
            anchor = _extract_anchor_name_from_html(resp.text)
            if anchor and (not anchor_name or anchor_name == kuaishou_id):
                new_anchor = anchor
            return status_val, "public_web", detail, new_anchor, new_avatar
    except Exception as exc:
        web_error = str(exc)

    if sandbase_fallback_enabled and target_uid and sandbase_key:
        try:
            info = _sb_live_info(target_uid)
            if info.get("anchor_name"):
                new_anchor = str(info["anchor_name"])[:128]
            if info.get("avatar_url"):
                new_avatar = str(info["avatar_url"])[:500]
            return (
                ("live" if info["is_live"] else "offline"),
                "sandbase_fallback",
                {"web_error": web_error, "is_live": info["is_live"]},
                new_anchor,
                new_avatar,
            )
        except Exception as sb_exc:
            return (
                "check_error",
                "sandbase_fallback",
                {"error": f"web={web_error}; sandbase={sb_exc}"},
                None,
                None,
            )

    return "check_error", "public_web", {"error": web_error or "Web probe failed"}, None, None


def probe_public_web_rooms_batch(
    db: Session,
    rooms: list[LiveRoom],
) -> dict[int, tuple[str, str, dict[str, Any]]]:
    """Probe multiple public_web rooms concurrently (falling back to sequential if monkeypatched)."""
    results: dict[int, tuple[str, str, dict[str, Any]]] = {}
    if not rooms:
        return results

    if len(rooms) <= 1 or probe_public_web_room is not _ORIGINAL_PROBE_PUBLIC_WEB_ROOM:
        for r in rooms:
            results[r.id] = probe_public_web_room(db, r)
        return results

    cookie_header = _get_live_web_cookie(db)
    sb_cands = _get_sandbase_candidates(db)
    sandbase_key = sb_cands[0][1] if sb_cands else None
    sb_net = get_sandbase_network_config(db)
    sb_base_url = sb_net["base_url"]
    sb_proxy_url = sb_net["proxy_url"] or None

    limits = httpx.Limits(max_connections=16, max_keepalive_connections=8)
    sb_client = create_sandbase_http_client(sb_proxy_url, timeout=10.0) if sb_proxy_url else None
    try:
        with httpx.Client(timeout=12.0, follow_redirects=True, limits=limits) as client:
            with ThreadPoolExecutor(max_workers=min(6, len(rooms))) as pool:
                fut_map = {
                    pool.submit(
                        _probe_public_web_room_http,
                        live_url=r.live_url,
                        target_uid=str(r.user_id or r.kuaishou_id or "").strip(),
                        kuaishou_id=r.kuaishou_id,
                        anchor_name=r.anchor_name,
                        sandbase_only=bool(r.sandbase_only),
                        sandbase_fallback_enabled=bool(r.sandbase_fallback_enabled),
                        cookie_header=cookie_header,
                        sandbase_key=sandbase_key,
                        client=client,
                        sandbase_base_url=sb_base_url,
                        sandbase_client=sb_client,
                    ): r
                    for r in rooms
                }
                for fut, room in fut_map.items():
                    try:
                        st, src, detail, new_anchor, new_avatar = fut.result()
                        if new_anchor:
                            room.anchor_name = new_anchor
                        if new_avatar:
                            room.avatar_url = new_avatar
                        results[room.id] = (st, src, detail)
                    except Exception as exc:
                        results[room.id] = ("check_error", "public_web", {"error": str(exc)})
    finally:
        if sb_client is not None:
            sb_client.close()
    return results


def apply_probe_result(
    db: Session,
    room: LiveRoom,
    probe_result: str,
    *,
    source_used: str,
    detail: dict[str, Any] | None = None,
    error_detail: str | None = None,
    now: datetime | None = None,
    global_debounce: int | None = None,
    http_client: httpx.Client | None = None,
) -> LiveRoom:
    """Apply probe outcome to room using strict debounce + check_error isolation."""
    ts_now = now or utcnow_naive()
    if ts_now.tzinfo is not None:
        ts_now = ts_now.astimezone(timezone.utc).replace(tzinfo=None)

    if global_debounce is None:
        cfg_val = _get_system_config_value(db, "live_monitor_debounce_count", 2)
        try:
            global_debounce = max(1, int(cfg_val))
        except Exception:
            global_debounce = 2

    threshold = (
        room.debounce_threshold
        if room.debounce_threshold is not None and room.debounce_threshold >= 1
        else global_debounce
    )

    if probe_result == "paused_auth":
        # CRITICAL: Never overwrite current_status, live_started_at, pending_status, pending_count!
        err_msg = error_detail or (detail or {}).get("error") or "授权令牌已过期，已暂停监控"
        if room.probe_health != "paused_auth":
            db.add(
                LiveStatusLog(
                    room_id=room.id,
                    event_type="auth_paused",
                    status=room.current_status,
                    source_used=source_used,
                    detail={"error": err_msg, **(detail or {})},
                    created_at=ts_now,
                )
            )
        room.probe_health = "paused_auth"
        room.last_checked_at = ts_now
        room.last_error = str(err_msg)[:2000]
        db.commit()
        db.refresh(room)
        return room

    if probe_result == "check_error":
        # CRITICAL: Never overwrite current_status, live_started_at, pending_status, pending_count!
        err_msg = error_detail or (detail or {}).get("error") or "Probe error"
        if room.probe_health != "error":
            db.add(
                LiveStatusLog(
                    room_id=room.id,
                    event_type="check_error",
                    status=room.current_status,
                    source_used=source_used,
                    detail={"error": err_msg, **(detail or {})},
                    created_at=ts_now,
                )
            )
        room.probe_health = "error"
        room.last_checked_at = ts_now
        room.last_error = str(err_msg)[:2000]
        db.commit()
        db.refresh(room)
        return room

    # Probe succeeded: "live" or "offline"
    if room.probe_health in ("error", "paused_auth"):
        db.add(
            LiveStatusLog(
                room_id=room.id,
                event_type="recovered",
                status=room.current_status,
                source_used=source_used,
                detail=detail,
                created_at=ts_now,
            )
        )
        room.probe_health = "ok"
        room.last_error = None

    room.last_checked_at = ts_now

    if room.current_status == "unknown":
        room.current_status = probe_result
        room.pending_status = None
        room.pending_count = 0
        room.last_error = None
        if probe_result == "live":
            room.live_started_at = ts_now
        db.commit()
        db.refresh(room)
        return room

    if probe_result == room.current_status:
        room.pending_status = None
        room.pending_count = 0
        room.last_error = None
        db.commit()
        db.refresh(room)
        return room

    # State differs from current_status -> increment debounce counter
    if room.pending_status == probe_result:
        room.pending_count += 1
    else:
        room.pending_status = probe_result
        room.pending_count = 1

    if room.pending_count >= threshold:
        room.current_status = probe_result
        room.pending_status = None
        room.pending_count = 0
        room.last_error = None

        account_id = room.kuaishou_id or room.user_id or room.input_raw
        notify_mode = (getattr(room, "notify_events", None) or "both").strip()

        if probe_result == "live":
            room.live_started_at = ts_now
            db.add(
                LiveStatusLog(
                    room_id=room.id,
                    event_type="live_start",
                    status="live",
                    source_used=source_used,
                    detail=detail,
                    created_at=ts_now,
                )
            )
            db.commit()
            if notify_mode in ("both", "live_start"):
                target_gids: list[int] = []
                if getattr(room, "feishu_group_ids_json", None):
                    try:
                        parsed_g = json.loads(room.feishu_group_ids_json)
                        if isinstance(parsed_g, list):
                            target_gids = [int(x) for x in parsed_g if str(x).isdigit() and int(x) > 0]
                    except Exception:
                        target_gids = []
                if room.feishu_group_id and room.feishu_group_id not in target_gids:
                    target_gids.insert(0, int(room.feishu_group_id))
                for gid in target_gids:
                    send_group_notification(
                        db,
                        gid,
                        room_id=room.id,
                        event_type="live_start",
                        anchor_name=room.anchor_name,
                        account_id=account_id,
                        event_time=ts_now,
                        duration_seconds=None,
                        live_url=room.live_url,
                        http_client=http_client,
                    )
        else:
            # Transition -> offline
            duration_seconds: int | None = None
            if room.live_started_at is not None:
                start_utc = room.live_started_at.replace(tzinfo=timezone.utc)
                now_utc = ts_now.replace(tzinfo=timezone.utc)
                duration_seconds = max(0, int((now_utc - start_utc).total_seconds()))
                session_key = f"{room.id}:{int(start_utc.timestamp())}"
            else:
                session_key = f"{room.id}:init"

            db.add(
                LiveStatusLog(
                    room_id=room.id,
                    event_type="live_end",
                    status="offline",
                    source_used=source_used,
                    duration_seconds=duration_seconds,
                    detail=detail,
                    created_at=ts_now,
                )
            )

            should_notify = room.last_offline_alert_session_key != session_key
            if should_notify:
                room.last_offline_alert_session_key = session_key

            room.live_started_at = None
            db.commit()

            if should_notify and notify_mode in ("both", "live_end"):
                target_gids_end: list[int] = []
                if getattr(room, "feishu_group_ids_json", None):
                    try:
                        parsed_g = json.loads(room.feishu_group_ids_json)
                        if isinstance(parsed_g, list):
                            target_gids_end = [int(x) for x in parsed_g if str(x).isdigit() and int(x) > 0]
                    except Exception:
                        target_gids_end = []
                if room.feishu_group_id and room.feishu_group_id not in target_gids_end:
                    target_gids_end.insert(0, int(room.feishu_group_id))
                for gid in target_gids_end:
                    send_group_notification(
                        db,
                        gid,
                        room_id=room.id,
                        event_type="live_end",
                        anchor_name=room.anchor_name,
                        account_id=account_id,
                        event_time=ts_now,
                        duration_seconds=duration_seconds,
                        live_url=room.live_url,
                        http_client=http_client,
                    )

        db.refresh(room)
        return room

    db.commit()
    db.refresh(room)
    if room.is_monitoring and 0 < room.pending_count < threshold:
        try:
            from app.jobs.live_job import schedule_live_room_recheck

            schedule_live_room_recheck(room.id, _get_debounce_recheck_sec(db))
        except Exception:
            pass
    return room


def check_single_room_now(
    db: Session,
    room: LiveRoom,
    *,
    http_client: httpx.Client | None = None,
) -> LiveRoom:
    if room.source_type == "dsp_authorized":
        batch_res = probe_dsp_authorized_batch(db, [room], http_client=http_client)
        probe_result, source_used, detail = batch_res.get(
            room.id, ("check_error", "dsp_authorized", {"error": "No probe result"})
        )
    else:
        probe_result, source_used, detail = probe_public_web_room(
            db, room, http_client=http_client
        )

    return apply_probe_result(
        db,
        room,
        probe_result,
        source_used=source_used,
        detail=detail,
        error_detail=detail.get("error") if isinstance(detail, dict) else None,
        http_client=http_client,
    )


def pause_live_rooms_for_expired_oauth_account(
    db: Session,
    *,
    account_id: int,
    label: str,
) -> int:
    """Pause monitoring probes for active DSP rooms bound to an expired OAuth account."""
    rooms = list(
        db.scalars(
            select(LiveRoom).where(
                LiveRoom.source_type == "dsp_authorized",
                LiveRoom.is_monitoring.is_(True),
                LiveRoom.oauth_account_id == account_id,
            )
        ).all()
    )
    if not rooms:
        return 0
    ts_now = utcnow_naive()
    err_msg = f"所属授权账号「{label}」令牌已过期，已暂停监控，恢复授权后自动继续"
    paused_count = 0
    for r in rooms:
        if r.probe_health != "paused_auth":
            db.add(
                LiveStatusLog(
                    room_id=r.id,
                    event_type="auth_paused",
                    status=r.current_status,
                    source_used="dsp_authorized",
                    detail={
                        "error": err_msg,
                        "oauth_account_id": account_id,
                        "oauth_account_name": label,
                    },
                    created_at=ts_now,
                )
            )
        r.probe_health = "paused_auth"
        r.last_error = err_msg[:2000]
        paused_count += 1
    db.commit()
    return paused_count


def resume_live_rooms_for_recovered_oauth_account(
    db: Session,
    *,
    account_id: int,
    label: str,
    brand_id: int | None = None,
) -> list[int]:
    """Clear paused_auth state on DSP rooms when an OAuth account recovers and return room IDs to re-probe."""
    unbound_cond = LiveRoom.oauth_account_id.is_(None)
    if brand_id is not None:
        unbound_cond = unbound_cond & (LiveRoom.brand_id == brand_id)

    rooms = list(
        db.scalars(
            select(LiveRoom).where(
                LiveRoom.source_type == "dsp_authorized",
                LiveRoom.is_monitoring.is_(True),
                LiveRoom.probe_health == "paused_auth",
                or_(LiveRoom.oauth_account_id == account_id, unbound_cond),
            )
        ).all()
    )
    if not rooms:
        return []
    ts_now = utcnow_naive()
    resumed_ids: list[int] = []
    for r in rooms:
        r.probe_health = "ok"
        r.last_error = None
        db.add(
            LiveStatusLog(
                room_id=r.id,
                event_type="auth_resumed",
                status=r.current_status,
                source_used="dsp_authorized",
                detail={
                    "oauth_account_id": account_id,
                    "oauth_account_name": label,
                },
                created_at=ts_now,
            )
        )
        resumed_ids.append(r.id)
    db.commit()
    return resumed_ids


def run_live_monitor_cycle(
    db: Session,
    *,
    respect_window: bool = True,
    sleep_between_rooms: bool = True,
    http_client: httpx.Client | None = None,
) -> dict[str, int]:
    if respect_window and not is_within_monitor_window(db):
        return {"skipped_window": 1, "checked": 0}

    from sqlalchemy import or_
    from app.core.rbac import get_demo_brand_ids

    demo_ids = get_demo_brand_ids(db)
    room_stmt = select(LiveRoom).where(LiveRoom.is_monitoring.is_(True))
    if demo_ids:
        room_stmt = room_stmt.where(or_(LiveRoom.brand_id.is_(None), LiveRoom.brand_id.notin_(demo_ids)))
    rooms = list(
        db.scalars(room_stmt.order_by(LiveRoom.id.asc())).all()
    )
    if not rooms:
        return {"skipped_window": 0, "checked": 0}

    dsp_rooms = [r for r in rooms if r.source_type == "dsp_authorized"]
    public_rooms = [r for r in rooms if r.source_type != "dsp_authorized"]
    checked = 0
    skipped_paused_auth = 0

    if dsp_rooms:
        expired_oauth_ids = set(
            db.scalars(
                select(KuaishouOAuthAccount.id).where(KuaishouOAuthAccount.status == "expired")
            ).all()
        )
        active_dsp_rooms: list[LiveRoom] = []
        for r in dsp_rooms:
            if (
                r.probe_health == "paused_auth"
                and r.oauth_account_id is not None
                and r.oauth_account_id in expired_oauth_ids
            ):
                skipped_paused_auth += 1
                continue
            active_dsp_rooms.append(r)

        if active_dsp_rooms:
            dsp_results = probe_dsp_authorized_batch(db, active_dsp_rooms, http_client=http_client)
            for r in active_dsp_rooms:
                probe_result, source_used, detail = dsp_results.get(
                    r.id, ("check_error", "dsp_authorized", {"error": "Missing DSP result"})
                )
                apply_probe_result(
                    db,
                    r,
                    probe_result,
                    source_used=source_used,
                    detail=detail,
                    error_detail=detail.get("error"),
                    http_client=http_client,
                )
                checked += 1

    for idx, r in enumerate(public_rooms):
        if sleep_between_rooms and idx > 0 and not r.sandbase_only:
            time.sleep(random.uniform(3.0, 7.0))
        probe_result, source_used, detail = probe_public_web_room(
            db, r, http_client=http_client
        )
        apply_probe_result(
            db,
            r,
            probe_result,
            source_used=source_used,
            detail=detail,
            error_detail=detail.get("error"),
            http_client=http_client,
        )
        checked += 1

    return {"skipped_window": 0, "checked": checked, "skipped_paused_auth": skipped_paused_auth}
