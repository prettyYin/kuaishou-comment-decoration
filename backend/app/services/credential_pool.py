from __future__ import annotations

import base64
import threading
import time
import uuid
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_json, encrypt_json, mask_secret
from app.database import get_active
from app.models.base import utcnow_naive
from app.models.system import CredentialPoolItem
from app.services.creator_visibility import cookies_to_header, normalize_cookies

YUNYEKA_BASE_URL = "https://9879852.top"

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

GENERIC_WEB_LABELS = {
    "磁力金牛后台扫码账号",
    "磁力金牛网页后台账号",
    "网页 Cookie 账号",
}

_WEB_GENERIC_NOISE_NAMES = {
    "登录",
    "立即登录",
    "扫码登录",
    "账号登录",
    "磁力智投",
    "磁力金牛",
    "磁力引擎",
    "快手",
    "快手直播",
    "广告投放平台",
    "首页",
    "工作台",
}

_NAME_KEY_PRIORITY = (
    "userName",
    "user_name",
    "nickName",
    "nickname",
    "ksUserName",
    "ksNickName",
    "ownerName",
    "name",
)

_ID_KEY_PRIORITY = (
    "advertiserId",
    "advertiser_id",
    "accountId",
    "account_id",
    "originUserId",
    "userId",
    "user_id",
)

_ADVERTISER_ONLY_KEYS = {
    "advertiserName",
    "advertiser_name",
    "corpName",
    "corp_name",
    "companyName",
    "company_name",
}

_DSP_USER_NAME_KEYS = (
    "userName",
    "user_name",
    "nickName",
    "nickname",
    "ksUserName",
    "ksNickName",
    "ownerName",
)

_DSP_USER_ID_KEYS = (
    "userId",
    "user_id",
    "originUserId",
)

_QR_SESSIONS_LOCK = threading.Lock()
_QR_SESSIONS: dict[str, dict[str, Any]] = {}


def _extract_cookie_value_from_list(
    cookies: list[dict[str, Any]], name: str
) -> str | None:
    for c in cookies:
        if c.get("name") == name and c.get("value") is not None:
            val = str(c.get("value")).strip()
            if val:
                return val
    return None


def _is_valid_detected_name(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s or len(s) > 60:
        return None
    if s in _WEB_GENERIC_NOISE_NAMES or s.startswith("http"):
        return None
    if s.isdigit():
        return None
    return s


def _extract_name_from_json(obj: Any, _depth: int = 0) -> tuple[str | None, str | None]:
    if _depth > 6:
        return None, None
    best_name: str | None = None
    best_id: str | None = None

    if isinstance(obj, dict):
        has_adv_context = (
            any(k in obj for k in _ADVERTISER_ONLY_KEYS)
            or "advertiserId" in obj
            or "advertiser_id" in obj
        )
        for key in _NAME_KEY_PRIORITY:
            if key == "name" and has_adv_context:
                continue
            if key in obj:
                cand = _is_valid_detected_name(obj.get(key))
                if cand:
                    best_name = cand
                    break
        for key in _ID_KEY_PRIORITY:
            if key in obj and obj.get(key) is not None:
                s_id = str(obj.get(key)).strip()
                if s_id:
                    best_id = s_id
                    break
        if best_name and best_id:
            return best_name, best_id
        for v in obj.values():
            if isinstance(v, (dict, list)):
                sub_name, sub_id = _extract_name_from_json(v, _depth + 1)
                if not best_name and sub_name:
                    best_name = sub_name
                if not best_id and sub_id:
                    best_id = sub_id
                if best_name and best_id:
                    return best_name, best_id
    elif isinstance(obj, list):
        for item in obj[:20]:
            if isinstance(item, (dict, list)):
                sub_name, sub_id = _extract_name_from_json(item, _depth + 1)
                if not best_name and sub_name:
                    best_name = sub_name
                if not best_id and sub_id:
                    best_id = sub_id
                if best_name and best_id:
                    return best_name, best_id
    return best_name, best_id


def _extract_dsp_user_from_response(
    url: str, obj: Any, _depth: int = 0, _in_owner_info: bool = False
) -> tuple[str | None, str | None]:
    if _depth == 0:
        low_url = (url or "").lower()
        if any(
            skip in low_url
            for skip in ("advertiser", "corp", "company", "account/list", "uc/list", "subaccount")
        ):
            return None, None
    if _depth > 6:
        return None, None
    best_name: str | None = None
    best_id: str | None = None

    if isinstance(obj, dict):
        for key in _DSP_USER_NAME_KEYS:
            if key in obj:
                cand = _is_valid_detected_name(obj.get(key))
                if cand:
                    best_name = cand
                    break
        if not best_name and _in_owner_info and "name" in obj:
            best_name = _is_valid_detected_name(obj.get("name"))

        for key in _DSP_USER_ID_KEYS:
            if key in obj and obj.get(key) is not None:
                s_id = str(obj.get(key)).strip()
                if s_id:
                    best_id = s_id
                    break

        if best_name and best_id:
            return best_name, best_id
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                sub_name, sub_id = _extract_dsp_user_from_response(
                    url,
                    v,
                    _depth + 1,
                    _in_owner_info=(_in_owner_info or k == "ownerInfo"),
                )
                if not best_name and sub_name:
                    best_name = sub_name
                if not best_id and sub_id:
                    best_id = sub_id
                if best_name and best_id:
                    return best_name, best_id
    elif isinstance(obj, list):
        for item in obj[:20]:
            if isinstance(item, (dict, list)):
                sub_name, sub_id = _extract_dsp_user_from_response(
                    url, item, _depth + 1, _in_owner_info=_in_owner_info
                )
                if not best_name and sub_name:
                    best_name = sub_name
                if not best_id and sub_id:
                    best_id = sub_id
                if best_name and best_id:
                    return best_name, best_id
    return best_name, best_id


def detect_web_account_profile(
    provider: str,
    cookies: list[dict[str, Any]],
    http_client: httpx.Client | None = None,
) -> dict[str, str | None]:
    uid_cookie = (
        _extract_cookie_value_from_list(cookies, "userId")
        or _extract_cookie_value_from_list(cookies, "kuaishou_user_id")
        or _extract_cookie_value_from_list(cookies, "advertiserId")
    )
    cookie_header = cookies_to_header(cookies)
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=10.0, follow_redirects=True)
    display_name: str | None = None
    account_id: str | None = uid_cookie
    kuaishou_id: str | None = None

    try:
        if provider == "kuaishou_dsp_web":
            esp_ph = _extract_cookie_value_from_list(cookies, "kuaishou.ad.esp_ph")
            dsp_ph = _extract_cookie_value_from_list(cookies, "kuaishou.ad.dsp_ph")

            # Primary: niu.e.kuaishou.com ESP user/info/v2
            # Secondary: ad.e.kuaishou.com DSP user/info/v2
            v2_probes: list[tuple[str, str]] = [
                (
                    f"https://niu.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.esp_ph={esp_ph}"
                    if esp_ph
                    else "https://niu.e.kuaishou.com/rest/ad/user/info/v2",
                    "https://niu.e.kuaishou.com",
                ),
                (
                    f"https://ad.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.dsp_ph={dsp_ph}"
                    if dsp_ph
                    else "https://ad.e.kuaishou.com/rest/ad/user/info/v2",
                    "https://ad.e.kuaishou.com",
                ),
            ]
            for url, origin in v2_probes:
                try:
                    resp = client.post(
                        url,
                        headers={
                            "Cookie": cookie_header,
                            "Origin": origin,
                            "Referer": f"{origin}/",
                            "User-Agent": _BROWSER_UA,
                        },
                        json={},
                    )
                    if resp.status_code >= 400:
                        continue
                    ct = resp.headers.get("content-type", "").lower()
                    if "json" not in ct and not resp.text.lstrip().startswith("{"):
                        continue
                    body = resp.json()
                    if not isinstance(body, dict):
                        continue
                    data = body.get("data") if isinstance(body.get("data"), dict) else {}
                    raw_uid = (
                        data.get("userId")
                        if data.get("userId") is not None
                        else (
                            data.get("user_id")
                            if data.get("user_id") is not None
                            else body.get("userId")
                        )
                    )
                    if raw_uid is not None and str(raw_uid).strip():
                        account_id = str(raw_uid).strip()
                    if data.get("kuaishouId") and not kuaishou_id:
                        kuaishou_id = str(data.get("kuaishouId")).strip() or None
                    cand_name = _is_valid_detected_name(
                        data.get("userName")
                        or data.get("user_name")
                        or data.get("nickName")
                        or data.get("nickname")
                        or body.get("userName")
                    )
                    if cand_name:
                        display_name = cand_name
                        break
                except Exception:
                    continue

            # Tertiary fallback 1: live.kuaishou.com userinfo
            if not display_name:
                try:
                    resp = client.post(
                        "https://live.kuaishou.com/live_api/baseuser/userinfo",
                        headers={
                            "Cookie": cookie_header,
                            "Referer": "https://live.kuaishou.com/",
                            "Origin": "https://live.kuaishou.com",
                            "User-Agent": _BROWSER_UA,
                        },
                        json={},
                    )
                    if resp.status_code < 400:
                        owner = (resp.json().get("data") or {}).get("ownerInfo") or {}
                        display_name = _is_valid_detected_name(owner.get("name"))
                        if owner.get("originUserId") is not None and not account_id:
                            account_id = str(owner.get("originUserId")).strip() or account_id
                        if owner.get("id"):
                            kuaishou_id = str(owner.get("id")).strip() or None
                except Exception:
                    pass

            # Tertiary fallback 2: legacy JSON user-info probes (never advertiserName/corpName)
            if not display_name:
                probes: list[tuple[str, str, dict[str, Any] | None]] = [
                    ("GET", "https://ad.e.kuaishou.com/rest/dsp/user/info", None),
                    ("POST", "https://niu.e.kuaishou.com/rest/esp/user/info", {}),
                    ("GET", "https://ad.e.kuaishou.com/rest/dsp/account/info", None),
                    ("GET", "https://ad.e.kuaishou.com/rest/n/dsp/account/info", None),
                    ("GET", "https://niu.e.kuaishou.com/rest/esp/account/info", None),
                    ("POST", "https://ad.e.kuaishou.com/rest/n/ad/account/info", {}),
                ]
                for method, url, body in probes:
                    try:
                        referer = (
                            "https://niu.e.kuaishou.com/"
                            if "niu.e.kuaishou.com" in url
                            else "https://ad.e.kuaishou.com/"
                        )
                        resp = client.request(
                            method,
                            url,
                            headers={
                                "Cookie": cookie_header,
                                "Referer": referer,
                                "User-Agent": _BROWSER_UA,
                            },
                            json=body,
                        )
                        if resp.status_code >= 400:
                            continue
                        ct = resp.headers.get("content-type", "").lower()
                        if "json" not in ct and not resp.text.lstrip().startswith("{"):
                            continue
                        cand_name, cand_id = _extract_name_from_json(resp.json())
                        if cand_id and not account_id:
                            account_id = cand_id
                        if cand_name:
                            display_name = cand_name
                            break
                    except Exception:
                        continue
    finally:
        if own_client:
            client.close()

    return {
        "display_name": display_name,
        "account_id": account_id,
        "kuaishou_id": kuaishou_id,
    }


def _extract_public_identifier(
    provider: str,
    payload: dict[str, Any],
    meta: dict[str, Any] | None = None,
    explicit: str | None = None,
) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    if provider == "yunyeka":
        tid = (
            payload.get("tokenId")
            or payload.get("token_id")
            or payload.get("TokenId")
            or payload.get("TokenID")
        )
        if tid is not None and str(tid).strip():
            return str(tid).strip()
    elif provider in ("kuaishou_dsp_web", "kuaishou_live_web"):
        cookies = payload.get("cookies") if isinstance(payload.get("cookies"), list) else []
        uid = _extract_cookie_value_from_list(cookies, "userId") or _extract_cookie_value_from_list(
            cookies, "kuaishou_user_id"
        )
        if uid:
            return uid
        if meta and meta.get("kuaishou_id"):
            return str(meta["kuaishou_id"]).strip()
        if meta and meta.get("nickname"):
            return str(meta["nickname"]).strip()
        if payload.get("nickname"):
            return str(payload["nickname"]).strip()
    return None


def mask_pool_item(item: CredentialPoolItem) -> dict[str, Any]:
    masked_summary: dict[str, str] = {}
    public_id = item.public_identifier
    try:
        dec = decrypt_json(item.encrypted_payload)
        if isinstance(dec, dict):
            for k, v in dec.items():
                if v is None or v == "":
                    continue
                if k in ("tokenId", "token_id", "TokenId", "TokenID"):
                    s_val = str(v).strip()
                    masked_summary["tokenId"] = s_val
                    if not public_id:
                        public_id = s_val
                elif k in ("cookies", "cookie"):
                    if isinstance(v, list):
                        masked_summary["cookie"] = f"已绑定 ({len(v)} 项 Cookie)"
                    else:
                        masked_summary["cookie"] = mask_secret(str(v), keep_prefix=6, keep_suffix=4)
                else:
                    masked_summary[k] = mask_secret(str(v), keep_prefix=4, keep_suffix=4)
    except Exception:
        masked_summary = {"error": "decrypt_failed"}

    return {
        "id": item.id,
        "provider": item.provider,
        "label": item.label,
        "public_identifier": public_id,
        "masked_summary": masked_summary,
        "meta": dict(item.meta or {}),
        "sort_order": item.sort_order,
        "is_active": item.is_active,
        "status": item.status,
        "last_checked_at": item.last_checked_at,
        "last_error": item.last_error,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def list_pool_items(db: Session, provider: str) -> list[CredentialPoolItem]:
    return list(
        db.scalars(
            select(CredentialPoolItem)
            .where(CredentialPoolItem.provider == provider)
            .order_by(CredentialPoolItem.sort_order.asc(), CredentialPoolItem.id.asc())
        ).all()
    )


def get_active_pool_items(db: Session, provider: str) -> list[CredentialPoolItem]:
    return list(
        db.scalars(
            select(CredentialPoolItem)
            .where(
                CredentialPoolItem.provider == provider,
                CredentialPoolItem.is_active.is_(True),
            )
            .order_by(CredentialPoolItem.sort_order.asc(), CredentialPoolItem.id.asc())
        ).all()
    )


def verify_esp_web_cookies(
    cookies: list[dict[str, Any]],
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Probe niu.e.kuaishou.com real user-info endpoint and merge Set-Cookie."""
    from app.services.session_guard import (
        AUTH_EXPIRED_TAG,
        is_web_auth_expired,
        merge_response_set_cookies,
    )

    esp_ph = _extract_cookie_value_from_list(cookies, "kuaishou.ad.esp_ph")
    esp_st = _extract_cookie_value_from_list(cookies, "kuaishou.ad.esp_st")
    if not esp_ph or not esp_st:
        return {
            "active": False,
            "auth_expired": True,
            "error": f"{AUTH_EXPIRED_TAG} 缺少磁力金牛(niu.e.kuaishou.com)登录凭据，请重新扫码",
            "updated_cookies": cookies,
            "cookies_changed": False,
        }

    cookie_header = cookies_to_header(cookies)
    if not cookie_header:
        return {
            "active": False,
            "auth_expired": True,
            "error": f"{AUTH_EXPIRED_TAG} Cookie 为空，请重新扫码",
            "updated_cookies": cookies,
            "cookies_changed": False,
        }

    probe_url = (
        f"https://niu.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.esp_ph={esp_ph}"
    )
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0, follow_redirects=False)
    try:
        resp = client.post(
            probe_url,
            headers={
                "Cookie": cookie_header,
                "Origin": "https://niu.e.kuaishou.com",
                "Referer": "https://niu.e.kuaishou.com/",
                "User-Agent": _BROWSER_UA,
                "Content-Type": "application/json",
            },
            json={},
        )
        loc = str(resp.headers.get("location") or "").lower()
        if resp.status_code in (301, 302, 303, 307, 308) and (
            "passport" in loc or "login" in loc
        ):
            return {
                "active": False,
                "auth_expired": True,
                "error": f"{AUTH_EXPIRED_TAG} 磁力金牛网页登录态已过期，请重新扫码",
                "updated_cookies": cookies,
                "cookies_changed": False,
            }
        if resp.status_code >= 500:
            return {
                "active": None,
                "auth_expired": False,
                "error": f"探测服务暂不可用 (HTTP {resp.status_code})",
                "updated_cookies": cookies,
                "cookies_changed": False,
            }

        body: dict[str, Any] | None = None
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = None

        if is_web_auth_expired(resp.status_code, body, resp.text):
            return {
                "active": False,
                "auth_expired": True,
                "error": f"{AUTH_EXPIRED_TAG} 磁力金牛网页登录态已过期，请重新扫码",
                "updated_cookies": cookies,
                "cookies_changed": False,
            }

        if resp.status_code >= 400:
            return {
                "active": None,
                "auth_expired": False,
                "error": f"探测返回 HTTP {resp.status_code}",
                "updated_cookies": cookies,
                "cookies_changed": False,
            }

        data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
        is_ok = bool(
            isinstance(body, dict)
            and (
                body.get("result") == 1
                or body.get("code") == 0
                or data.get("userId") is not None
                or data.get("user_id") is not None
                or data.get("userName")
            )
        )
        if is_ok:
            merged_cookies, changed = merge_response_set_cookies(cookies, resp)
            raw_uid = (
                data.get("userId")
                if data.get("userId") is not None
                else (
                    data.get("user_id")
                    if data.get("user_id") is not None
                    else (body.get("userId") if isinstance(body, dict) else None)
                )
            )
            display_name = _is_valid_detected_name(
                data.get("userName")
                or data.get("user_name")
                or data.get("nickName")
                or data.get("nickname")
                or (body.get("userName") if isinstance(body, dict) else None)
            )
            kuaishou_id = (
                str(data.get("kuaishouId")).strip() or None
                if data.get("kuaishouId")
                else None
            )
            return {
                "active": True,
                "auth_expired": False,
                "display_name": display_name,
                "account_id": str(raw_uid).strip() if raw_uid is not None else None,
                "kuaishou_id": kuaishou_id,
                "updated_cookies": merged_cookies,
                "cookies_changed": changed,
            }

        err_msg = (
            str(
                (body or {}).get("message")
                or (body or {}).get("msg")
                or (body or {}).get("error_msg")
                or "登录态校验未通过"
            )
        )
        return {
            "active": False,
            "auth_expired": True,
            "error": f"{AUTH_EXPIRED_TAG} {err_msg}",
            "updated_cookies": cookies,
            "cookies_changed": False,
        }
    except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
        return {
            "active": None,
            "auth_expired": False,
            "error": f"网络探测超时: {exc}",
            "updated_cookies": cookies,
            "cookies_changed": False,
        }
    except Exception as exc:
        return {
            "active": None,
            "auth_expired": False,
            "error": str(exc),
            "updated_cookies": cookies,
            "cookies_changed": False,
        }
    finally:
        if own_client:
            client.close()


def select_dsp_web_pool_items(
    db: Session,
    *,
    oauth_account_id: int | None = None,
    brand_id: int | None = None,
    advertiser_id: str | None = None,
) -> list[CredentialPoolItem]:
    """Return active kuaishou_dsp_web items ordered by affinity (oauth -> adv -> name -> brand -> rest)."""
    from app.models.system import KuaishouOAuthAccount

    items = list(
        db.scalars(
            select(CredentialPoolItem)
            .where(
                CredentialPoolItem.provider == "kuaishou_dsp_web",
                CredentialPoolItem.is_active.is_(True),
            )
            .order_by(CredentialPoolItem.sort_order.asc(), CredentialPoolItem.id.asc())
        ).all()
    )
    if not items:
        return []

    oauth_name: str | None = None
    if oauth_account_id is not None:
        oa = get_active(db, KuaishouOAuthAccount, int(oauth_account_id))
        if oa is not None and oa.account_name:
            oauth_name = oa.account_name.strip()

    adv_str = str(advertiser_id).strip() if advertiser_id else None

    def _score(it: CredentialPoolItem) -> tuple[int, int, int, int]:
        meta = it.meta if isinstance(it.meta, dict) else {}
        it_oaid = meta.get("oauth_account_id")
        try:
            it_oaid_int = int(it_oaid) if it_oaid is not None and str(it_oaid).strip() != "" else None
        except (TypeError, ValueError):
            it_oaid_int = None

        it_bid = meta.get("brand_id")
        try:
            it_bid_int = int(it_bid) if it_bid is not None and str(it_bid).strip() != "" else None
        except (TypeError, ValueError):
            it_bid_int = None

        managed_advs = [str(x).strip() for x in (meta.get("managed_advertiser_ids") or []) if x]
        lbl = (it.label or "").strip()

        if oauth_account_id is not None and it_oaid_int == int(oauth_account_id):
            rank = 0
        elif adv_str and adv_str in managed_advs:
            rank = 1
        elif oauth_name and lbl and (oauth_name in lbl or lbl in oauth_name):
            rank = 2
        elif brand_id is not None and it_bid_int == int(brand_id):
            rank = 3
        else:
            rank = 4

        err_penalty = 1 if it.status == "error" else 0
        return (rank, err_penalty, int(it.sort_order or 0), int(it.id))

    return sorted(items, key=_score)


def select_dsp_web_pool_item(
    db: Session,
    *,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
) -> CredentialPoolItem | None:
    items = select_dsp_web_pool_items(
        db,
        oauth_account_id=oauth_account_id,
        brand_id=brand_id,
        advertiser_id=advertiser_id,
    )
    return items[0] if items else None


def record_dsp_web_managed_advertiser(
    db: Session,
    item: CredentialPoolItem,
    advertiser_id: str | None,
) -> None:
    adv_str = str(advertiser_id).strip() if advertiser_id else ""
    if not adv_str:
        return
    meta = dict(item.meta or {})
    existing = [str(x).strip() for x in (meta.get("managed_advertiser_ids") or []) if x]
    if adv_str in existing:
        return
    existing.append(adv_str)
    meta["managed_advertiser_ids"] = existing[-100:]
    item.meta = meta
    db.flush()


def decrypt_pool_item_payload(item: CredentialPoolItem) -> dict[str, Any]:
    dec = decrypt_json(item.encrypted_payload)
    return dec if isinstance(dec, dict) else {}


def create_pool_item(
    db: Session,
    *,
    provider: str,
    label: str | None = None,
    payload: dict[str, Any],
    public_identifier: str | None = None,
    meta: dict[str, Any] | None = None,
    sort_order: int | None = None,
    is_active: bool = True,
    created_by: int | None = None,
) -> CredentialPoolItem:
    clean_payload = {k: v for k, v in payload.items() if v is not None and v != ""}
    if provider == "sandbase":
        api_key = str(
            clean_payload.get("api_key")
            or clean_payload.get("key")
            or clean_payload.get("token")
            or ""
        ).strip()
        if not api_key:
            raise ValueError("SandBase API Key 不能为空")
        clean_payload = {"api_key": api_key}
    elif provider == "yunyeka":
        tid = str(
            clean_payload.get("tokenId")
            or clean_payload.get("token_id")
            or clean_payload.get("TokenID")
            or ""
        ).strip()
        tkey = str(
            clean_payload.get("tokenKey")
            or clean_payload.get("token_key")
            or clean_payload.get("TokenKey")
            or ""
        ).strip()
        if not tid or not tkey:
            raise ValueError("嗨创 TokenID 与 TokenKey 均不能为空")
        clean_payload = {"tokenId": tid, "tokenKey": tkey}
    elif provider == "kuaishou_dsp_web":
        raw_ck = clean_payload.get("cookies") or clean_payload.get("cookie")
        normalized = normalize_cookies(raw_ck)
        clean_payload = {"cookies": normalized}

    if sort_order is None:
        max_order = db.scalar(
            select(func.max(CredentialPoolItem.sort_order)).where(
                CredentialPoolItem.provider == provider
            )
        )
        sort_order = (int(max_order) + 1) if max_order is not None else 0

    meta_dict = dict(meta or {})
    clean_label = (label or "").strip()
    if provider == "kuaishou_dsp_web":
        if not clean_label or clean_label in GENERIC_WEB_LABELS or not public_identifier:
            try:
                detected = detect_web_account_profile(provider, clean_payload.get("cookies") or [])
                if detected.get("display_name"):
                    meta_dict["detected_name"] = detected["display_name"]
                    if not clean_label or clean_label in GENERIC_WEB_LABELS:
                        clean_label = str(detected["display_name"])
                if detected.get("kuaishou_id"):
                    meta_dict["kuaishou_id"] = detected["kuaishou_id"]
                if not public_identifier and detected.get("account_id"):
                    public_identifier = str(detected["account_id"])
            except Exception:
                pass
        if "custom_label" not in meta_dict:
            det_name_meta = str(meta_dict.get("detected_name") or "").strip()
            meta_dict["custom_label"] = bool(
                clean_label
                and clean_label not in GENERIC_WEB_LABELS
                and clean_label != det_name_meta
            )

    pub_id = _extract_public_identifier(provider, clean_payload, meta_dict, public_identifier)
    fallback_label = (
        "磁力金牛后台扫码账号"
        if provider == "kuaishou_dsp_web"
        else f"{provider} #{sort_order + 1}"
    )

    item = CredentialPoolItem(
        provider=provider,
        label=clean_label or fallback_label,
        public_identifier=pub_id,
        encrypted_payload=encrypt_json(clean_payload),
        meta=meta_dict,
        sort_order=sort_order,
        is_active=is_active,
        status="active" if is_active else "disabled",
        created_by=created_by,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def update_pool_item(
    db: Session,
    item: CredentialPoolItem,
    *,
    label: str | None = None,
    payload: dict[str, Any] | None = None,
    public_identifier: str | None = None,
    meta: dict[str, Any] | None = None,
    sort_order: int | None = None,
    is_active: bool | None = None,
    status: str | None = None,
    updated_by: int | None = None,
) -> CredentialPoolItem:
    merged_meta = dict(item.meta or {})
    meta_changed = False
    if meta is not None:
        merged_meta.update(meta)
        if item.provider == "kuaishou_dsp_web" and "brand_id" in meta:
            raw_bid = meta.get("brand_id")
            if raw_bid is None or str(raw_bid).strip() == "":
                merged_meta.pop("brand_id", None)
                merged_meta.pop("brand_name", None)
            else:
                from app.models.auth import Brand

                try:
                    bid_int = int(raw_bid)
                    merged_meta["brand_id"] = bid_int
                    brand_obj = get_active(db, Brand, bid_int)
                    merged_meta["brand_name"] = brand_obj.name if brand_obj else None
                except (TypeError, ValueError):
                    merged_meta.pop("brand_id", None)
                    merged_meta.pop("brand_name", None)
        if item.provider == "kuaishou_dsp_web" and "oauth_account_id" in meta:
            raw_oaid = meta.get("oauth_account_id")
            if raw_oaid is None or str(raw_oaid).strip() == "":
                merged_meta.pop("oauth_account_id", None)
                merged_meta.pop("oauth_account_name", None)
            else:
                from app.models.auth import Brand
                from app.models.system import KuaishouOAuthAccount

                try:
                    oaid_int = int(raw_oaid)
                    oa_obj = get_active(db, KuaishouOAuthAccount, oaid_int)
                    if oa_obj is not None:
                        merged_meta["oauth_account_id"] = oa_obj.id
                        merged_meta["oauth_account_name"] = oa_obj.account_name
                        if not merged_meta.get("brand_id") and oa_obj.brand_id is not None:
                            merged_meta["brand_id"] = oa_obj.brand_id
                            b_obj = get_active(db, Brand, oa_obj.brand_id)
                            merged_meta["brand_name"] = b_obj.name if b_obj else None
                except (TypeError, ValueError):
                    merged_meta.pop("oauth_account_id", None)
                    merged_meta.pop("oauth_account_name", None)
        meta_changed = True

    old_label = (item.label or "").strip()
    if label is not None and label.strip():
        new_label = label.strip()
        item.label = new_label
        if item.provider == "kuaishou_dsp_web" and new_label != old_label:
            detected_name = str(merged_meta.get("detected_name") or "").strip()
            if new_label in GENERIC_WEB_LABELS or (detected_name and new_label == detected_name):
                merged_meta["custom_label"] = False
            else:
                merged_meta["custom_label"] = True
            meta_changed = True

    recovered_dsp_cookies = False
    if payload:
        existing = decrypt_pool_item_payload(item)
        for k, v in payload.items():
            if v is not None and v != "":
                existing[k] = v
        if item.provider == "kuaishou_dsp_web":
            raw_ck = existing.get("cookies") or existing.get("cookie")
            if raw_ck:
                normalized_ck = normalize_cookies(raw_ck)
                existing = {"cookies": normalized_ck}
                probe_res = verify_esp_web_cookies(normalized_ck)
                if probe_res.get("active") is True:
                    existing = {"cookies": probe_res.get("updated_cookies") or normalized_ck}
                    item.status = "active" if (is_active is None or is_active) else "disabled"
                    item.last_error = None
                    item.last_checked_at = utcnow_naive()
                    recovered_dsp_cookies = True
                elif probe_res.get("active") is False:
                    item.status = "error"
                    item.last_error = str(probe_res.get("error") or "登录态已过期")
                    item.last_checked_at = utcnow_naive()
        item.encrypted_payload = encrypt_json(existing)
        pub_id = _extract_public_identifier(item.provider, existing, merged_meta, public_identifier)
        if pub_id:
            if item.provider == "yunyeka" or (public_identifier is not None and public_identifier.strip()) or not item.public_identifier:
                item.public_identifier = pub_id
    elif public_identifier is not None:
        item.public_identifier = public_identifier.strip() or None

    if meta_changed:
        item.meta = merged_meta
    if sort_order is not None:
        item.sort_order = sort_order
    if is_active is not None:
        item.is_active = is_active
        if not is_active:
            item.status = "disabled"
        elif item.status == "disabled":
            item.status = "active"
    if status is not None:
        item.status = status
    if updated_by is not None:
        item.updated_by = updated_by

    item.updated_at = utcnow_naive()
    db.commit()
    db.refresh(item)
    if recovered_dsp_cookies and item.status == "active":
        from app.services.session_guard import handle_account_recovered

        handle_account_recovered(
            db,
            account_kind="kuaishou_dsp_web",
            account_id=item.id,
            label=item.label,
            brand_id=(item.meta or {}).get("brand_id"),
        )
    return item


def delete_pool_item(
    db: Session, item: CredentialPoolItem, *, deleted_by: int | None = None
) -> None:
    from app.models.base import mark_soft_deleted

    mark_soft_deleted(item, deleted_by, utcnow_naive())
    db.commit()


def mark_pool_item_status(
    db: Session,
    item: CredentialPoolItem,
    *,
    status: str,
    error: str | None = None,
    meta_updates: dict[str, Any] | None = None,
) -> None:
    item.status = status
    item.last_checked_at = utcnow_naive()
    item.last_error = error
    if meta_updates:
        merged = dict(item.meta or {})
        merged.update(meta_updates)
        item.meta = merged
    db.commit()


def test_pool_item(
    db: Session,
    item: CredentialPoolItem,
    *,
    http_client: httpx.Client | None = None,
    notify_on_change: bool = True,
) -> CredentialPoolItem:
    payload = decrypt_pool_item_payload(item)
    now = utcnow_naive()

    if item.provider == "yunyeka":
        tid = str(
            payload.get("tokenId")
            or payload.get("token_id")
            or payload.get("TokenID")
            or ""
        ).strip()
        tkey = str(
            payload.get("tokenKey")
            or payload.get("token_key")
            or payload.get("TokenKey")
            or ""
        ).strip()
        if not tid or not tkey:
            mark_pool_item_status(db, item, status="error", error="嗨创 TokenID 或 TokenKey 缺失")
            return item

        own_client = http_client is None
        client = http_client or httpx.Client(timeout=15.0)
        try:
            resp = client.post(
                f"{YUNYEKA_BASE_URL}/api/user/getInfo",
                data={"tokenId": tid, "tokenKey": tkey},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            resp.raise_for_status()
            body = resp.json()
            if int(body.get("status", 0) or 0) != 1:
                raise RuntimeError(str(body.get("message") or "嗨创接口返回失败"))
            data = body.get("data") or {}
            raw_bal = str(data.get("userBalance") or "0").replace(",", "").strip()
            bal_str = str(Decimal(raw_bal))
            new_status = "active" if Decimal(bal_str) > Decimal("0") else "exhausted"
            mark_pool_item_status(
                db,
                item,
                status=new_status if item.is_active else "disabled",
                error=None if Decimal(bal_str) > Decimal("0") else "账户余额为 0",
                meta_updates={
                    "balance": bal_str,
                    "userName": data.get("userName"),
                    "haichuang_user_id": data.get("id"),
                },
            )
        except Exception as exc:
            mark_pool_item_status(db, item, status="error", error=str(exc))
        finally:
            if own_client:
                client.close()
        db.refresh(item)
        return item

    if item.provider == "sandbase":
        api_key = str(payload.get("api_key") or "").strip()
        if len(api_key) < 8:
            mark_pool_item_status(db, item, status="error", error="SandBase API Key 格式无效")
        else:
            from app.services.sandbase import probe_sandbase_api_key

            probed_status, probed_error, probed_meta = probe_sandbase_api_key(
                db, api_key, http_client=http_client
            )
            mark_pool_item_status(
                db,
                item,
                status=probed_status if item.is_active else "disabled",
                error=probed_error,
                meta_updates={**probed_meta, "validated_at": now.isoformat()},
            )
        db.refresh(item)
        return item

    if item.provider == "kuaishou_dsp_web":
        from app.services.session_guard import (
            AUTH_EXPIRED_TAG,
            handle_account_expired,
            handle_account_recovered,
        )

        cookies_raw = payload.get("cookies") or payload.get("cookie")
        try:
            cookies = normalize_cookies(cookies_raw)
        except Exception as exc:
            err_msg = f"{AUTH_EXPIRED_TAG} {exc}"
            mark_pool_item_status(db, item, status="error", error=err_msg)
            if notify_on_change and item.is_active:
                handle_account_expired(
                    db,
                    account_kind="kuaishou_dsp_web",
                    account_id=item.id,
                    label=item.label,
                    error_msg=err_msg,
                    brand_id=(item.meta or {}).get("brand_id"),
                )
            db.refresh(item)
            return item

        probe_res = verify_esp_web_cookies(cookies, http_client=http_client)
        active_flag = probe_res.get("active")
        if active_flag is True:
            updated_cookies = probe_res.get("updated_cookies") or cookies
            if probe_res.get("cookies_changed"):
                item.encrypted_payload = encrypt_json({"cookies": updated_cookies})
            meta_updates: dict[str, Any] = {
                "cookie_count": len(updated_cookies),
                "has_esp_tag_cookie": True,
                "esp_tag_message": "已包含磁力金牛打标凭据",
            }
            old_detected_name = str((item.meta or {}).get("detected_name") or "").strip()
            det_name = probe_res.get("display_name")
            det_id = probe_res.get("account_id")
            if det_name:
                meta_updates["detected_name"] = det_name
                current_label = (item.label or "").strip()
                is_custom_label = bool((item.meta or {}).get("custom_label"))
                if (
                    not current_label
                    or current_label in GENERIC_WEB_LABELS
                    or (
                        not is_custom_label
                        and (
                            (old_detected_name and current_label == old_detected_name)
                            or (item.meta or {}).get("login_method") == "qr_scan"
                        )
                    )
                ):
                    item.label = str(det_name)
            if probe_res.get("kuaishou_id"):
                meta_updates["kuaishou_id"] = probe_res["kuaishou_id"]
            if det_id and not item.public_identifier:
                item.public_identifier = str(det_id)

            mark_pool_item_status(
                db,
                item,
                status="active" if item.is_active else "disabled",
                error=None,
                meta_updates=meta_updates,
            )
            if notify_on_change and item.is_active:
                handle_account_recovered(
                    db,
                    account_kind="kuaishou_dsp_web",
                    account_id=item.id,
                    label=item.label,
                    brand_id=(item.meta or {}).get("brand_id"),
                )
        elif active_flag is False:
            err_msg = str(probe_res.get("error") or f"{AUTH_EXPIRED_TAG} 登录态已过期")
            mark_pool_item_status(db, item, status="error", error=err_msg)
            if notify_on_change and probe_res.get("auth_expired") and item.is_active:
                handle_account_expired(
                    db,
                    account_kind="kuaishou_dsp_web",
                    account_id=item.id,
                    label=item.label,
                    error_msg=err_msg,
                    brand_id=(item.meta or {}).get("brand_id"),
                )
        else:
            # Transient network/server error: only refresh timestamp, do not mark expired
            item.last_checked_at = now
            db.commit()

        db.refresh(item)
        return item

    return item


def _extract_qr_data_url(page: Any) -> str | None:
    """Extract the crisp native QR code image (or tight element screenshot) from viewport."""
    try:
        native_src = page.evaluate("""() => {
            const vw = window.innerWidth || 1280;
            const vh = window.innerHeight || 840;
            const candidates = [];
            for (const el of document.querySelectorAll('img')) {
                const src = el.getAttribute('src') || el.src || '';
                if (!src.startsWith('data:image/')) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 80 || r.height < 80 || r.width > 420 || r.height > 420) continue;
                if (Math.abs(r.width - r.height) > 24) continue;
                if (r.right <= 0 || r.bottom <= 0 || r.left >= vw || r.top >= vh) continue;
                const cls = (el.className || '').toLowerCase();
                const isQrClass = cls.includes('qr') ? 1 : 0;
                const dist = Math.hypot((r.left + r.width / 2) - vw / 2, (r.top + r.height / 2) - vh / 2);
                candidates.push({ src, isQrClass, dist });
            }
            candidates.sort((a, b) => (b.isQrClass - a.isQrClass) || (a.dist - b.dist));
            return candidates.length ? candidates[0].src : null;
        }""")
        if isinstance(native_src, str) and native_src.startswith("data:image/"):
            return native_src
    except Exception:
        pass

    try:
        for selector in (
            "img.qrcode-img",
            "img[class*='qr']",
            "canvas[class*='qr']",
        ):
            loc = page.locator(selector).first
            if loc.is_visible(timeout=400):
                shot = loc.screenshot()
                return "data:image/png;base64," + base64.b64encode(shot).decode("ascii")
    except Exception:
        pass
    return None


def _extract_dom_account_name(page: Any, provider: str | None = None) -> str | None:
    try:
        selectors = (
            [
                "[class*='user-name']",
                "[class*='username']",
                "[class*='nick']",
                "header [class*='user']",
            ]
            if provider == "kuaishou_dsp_web"
            else [
                "[class*='user-name']",
                "[class*='username']",
                "[class*='nick']",
                "header [class*='name']",
            ]
        )
        cand = page.evaluate("""(selectors) => {
            const noise = new Set([
                '登录', '立即登录', '扫码登录', '账号登录', '磁力智投', '磁力金牛',
                '磁力引擎', '快手', '快手直播', '广告投放平台', '首页', '工作台'
            ]);
            for (const sel of selectors) {
                const els = document.querySelectorAll(sel);
                for (const el of els) {
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) continue;
                    const text = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
                    if (!text || text.length > 40 || noise.has(text) || /^\\d+$/.test(text)) continue;
                    return text;
                }
            }
            return null;
        }""", selectors)
        return _is_valid_detected_name(cand)
    except Exception:
        return None


def _run_web_qr_worker(session_id: str, provider: str, custom_label: str) -> None:
    target_url = "https://niu.e.kuaishou.com/"
    fallback_label = "磁力金牛后台扫码账号"
    auth_cookie_names = {
        "kuaishou.server.web_st",
        "kuaishou.server.web_ph",
        "passToken",
        "kuaishou.ad.dsp_st",
        "kuaishou.ad.esp_st",
        "kuaishou.ad.esp_ph",
        "userId",
    }

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception as exc:
        with _QR_SESSIONS_LOCK:
            if session_id in _QR_SESSIONS:
                _QR_SESSIONS[session_id]["status"] = "error"
                _QR_SESSIONS[session_id]["error"] = f"Playwright 不可用: {exc}"
        return

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True, channel="chrome")
            context = browser.new_context(
                viewport={"width": 1280, "height": 840},
                device_scale_factor=2,
            )
            page = context.new_page()
            captured_profile: dict[str, str | None] = {"display_name": None, "account_id": None}

            def _on_response(resp: Any) -> None:
                try:
                    url = str(resp.url or "")
                    if "kuaishou.com" not in url:
                        return
                    if any(skip in url for skip in ("qrcode", "qr/scan", "login/check", ".js", ".css", ".png")):
                        return
                    ct = (resp.headers or {}).get("content-type", "").lower()
                    if "json" not in ct:
                        return
                    data = resp.json()
                    if provider == "kuaishou_dsp_web":
                        cand_name, cand_id = _extract_dsp_user_from_response(url, data)
                    else:
                        cand_name, cand_id = _extract_name_from_json(data)
                    if cand_name and not captured_profile["display_name"]:
                        captured_profile["display_name"] = cand_name
                    if cand_id and not captured_profile["account_id"]:
                        captured_profile["account_id"] = cand_id
                except Exception:
                    pass

            page.on("response", _on_response)
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(2.0)

            # Step 1: Open login modal if not already open
            for text in ("登录", "立即登录"):
                try:
                    btn = page.locator(f"text={text}").first
                    if btn.is_visible(timeout=1000):
                        btn.click(timeout=1500)
                        time.sleep(1.5)
                        break
                except Exception:
                    continue

            # Step 2: Explicitly switch to 扫码登录 tab (essential for ad.e.kuaishou.com)
            for qr_tab_text in ("扫码登录", "二维码登录"):
                try:
                    tab = page.locator(f"text={qr_tab_text}").first
                    if tab.is_visible(timeout=1200):
                        tab.click(timeout=1500)
                        time.sleep(1.8)
                        break
                except Exception:
                    continue

            qr_b64 = _extract_qr_data_url(page)
            if not qr_b64:
                png_bytes = page.screenshot(full_page=False)
                qr_b64 = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

            with _QR_SESSIONS_LOCK:
                if session_id in _QR_SESSIONS:
                    _QR_SESSIONS[session_id]["qr_image_base64"] = qr_b64
                    _QR_SESSIONS[session_id]["status"] = "pending"

            deadline = time.monotonic() + 180.0
            last_shot = time.monotonic()
            while time.monotonic() < deadline:
                with _QR_SESSIONS_LOCK:
                    sess = _QR_SESSIONS.get(session_id)
                    if not sess or sess.get("status") in ("cancelled", "confirmed", "error"):
                        break

                cookies = context.cookies()
                cookie_names = {c.get("name") for c in cookies if c.get("name")}
                if cookie_names & auth_cookie_names:
                    # Wait briefly for post-login redirect & profile XHR/DOM render
                    wait_sec = 4.5 if provider == "kuaishou_dsp_web" else 1.5
                    time.sleep(wait_sec)
                    cookies = context.cookies()
                    if provider == "kuaishou_dsp_web" and not any(
                        c.get("name") == "kuaishou.ad.esp_ph" and c.get("value")
                        for c in cookies
                    ):
                        try:
                            page.goto(
                                "https://niu.e.kuaishou.com/",
                                wait_until="domcontentloaded",
                                timeout=20000,
                            )
                            time.sleep(3.0)
                            cookies = context.cookies()
                        except Exception:
                            pass
                    uid = next(
                        (str(c.get("value")) for c in cookies if c.get("name") == "userId"),
                        None,
                    )
                    api_profile = detect_web_account_profile(provider, cookies)
                    if provider == "kuaishou_dsp_web" and not api_profile.get("display_name"):
                        try:
                            live_page = context.new_page()
                            live_page.goto("https://live.kuaishou.com/", wait_until="domcontentloaded", timeout=15000)
                            time.sleep(2.5)
                            all_cookies = context.cookies()
                            seen_cookie_keys = {
                                (str(c.get("name") or ""), str(c.get("domain") or ""))
                                for c in cookies
                            }
                            for c in all_cookies:
                                ck = (str(c.get("name") or ""), str(c.get("domain") or ""))
                                if ck not in seen_cookie_keys:
                                    cookies.append(c)
                                    seen_cookie_keys.add(ck)
                            live_profile = detect_web_account_profile(provider, cookies)
                            if live_profile.get("display_name"):
                                api_profile = live_profile
                            live_page.close()
                        except Exception:
                            pass
                    dom_name = (
                        None
                        if (api_profile.get("display_name") or captured_profile.get("display_name"))
                        else _extract_dom_account_name(page, provider=provider)
                    )
                    detected_name = (
                        api_profile.get("display_name")
                        or captured_profile.get("display_name")
                        or dom_name
                    )
                    public_id = (
                        api_profile.get("account_id")
                        or captured_profile.get("account_id")
                        or uid
                    )
                    final_label = custom_label or detected_name or fallback_label
                    with _QR_SESSIONS_LOCK:
                        if session_id in _QR_SESSIONS:
                            _QR_SESSIONS[session_id]["cookies"] = cookies
                            _QR_SESSIONS[session_id]["label"] = final_label
                            _QR_SESSIONS[session_id]["detected_name"] = detected_name
                            _QR_SESSIONS[session_id]["public_identifier"] = public_id
                            _QR_SESSIONS[session_id]["kuaishou_id"] = api_profile.get("kuaishou_id")
                            _QR_SESSIONS[session_id]["nickname"] = public_id or final_label
                            _QR_SESSIONS[session_id]["status"] = "confirmed"
                    break

                if time.monotonic() - last_shot >= 3.0:
                    try:
                        refreshed_qr = _extract_qr_data_url(page)
                        if refreshed_qr:
                            with _QR_SESSIONS_LOCK:
                                if session_id in _QR_SESSIONS:
                                    _QR_SESSIONS[session_id]["qr_image_base64"] = refreshed_qr
                    except Exception:
                        pass
                    last_shot = time.monotonic()

                time.sleep(1.5)
            else:
                with _QR_SESSIONS_LOCK:
                    if session_id in _QR_SESSIONS and _QR_SESSIONS[session_id]["status"] == "pending":
                        _QR_SESSIONS[session_id]["status"] = "expired"

            browser.close()
    except Exception as exc:
        with _QR_SESSIONS_LOCK:
            if session_id in _QR_SESSIONS:
                _QR_SESSIONS[session_id]["status"] = "error"
                _QR_SESSIONS[session_id]["error"] = str(exc)


def start_web_qr_session(
    provider: str,
    label: str | None = None,
    *,
    target_item_id: int | None = None,
    brand_id: int | None = None,
) -> dict[str, Any]:
    if provider != "kuaishou_dsp_web":
        raise ValueError("仅支持磁力金牛后台账号扫码登录")
    session_id = uuid.uuid4().hex
    custom_label = (label or "").strip()
    pending_label = custom_label or "磁力金牛后台扫码账号"
    with _QR_SESSIONS_LOCK:
        _QR_SESSIONS[session_id] = {
            "session_id": session_id,
            "provider": provider,
            "label": pending_label,
            "target_item_id": target_item_id,
            "brand_id": brand_id,
            "status": "initializing",
            "qr_image_base64": None,
            "cookies": None,
            "detected_name": None,
            "public_identifier": None,
            "kuaishou_id": None,
            "nickname": None,
            "saved_item_id": None,
            "error": None,
            "created_at": time.monotonic(),
        }
    t = threading.Thread(
        target=_run_web_qr_worker,
        args=(session_id, provider, custom_label),
        daemon=True,
    )
    t.start()
    return {
        "session_id": session_id,
        "provider": provider,
        "label": pending_label,
        "status": "initializing",
        "qr_image_base64": None,
        "saved_item_id": None,
        "error": None,
    }


def get_web_qr_session_status(
    db: Session,
    session_id: str,
    *,
    created_by: int | None = None,
) -> dict[str, Any]:
    with _QR_SESSIONS_LOCK:
        sess = _QR_SESSIONS.get(session_id)
        if not sess:
            raise ValueError("扫码会话不存在或已过期")
        snapshot = dict(sess)

    if snapshot["status"] == "confirmed" and snapshot.get("saved_item_id") is None:
        from app.services.session_guard import handle_account_recovered

        cookies = snapshot.get("cookies") or []
        target_item_id = snapshot.get("target_item_id")
        meta: dict[str, Any] = {
            "login_method": "qr_scan",
            "cookie_count": len(cookies),
            "has_esp_tag_cookie": any(
                c.get("name") == "kuaishou.ad.esp_ph" and bool(c.get("value"))
                for c in cookies
            ),
        }
        if snapshot.get("detected_name"):
            meta["detected_name"] = snapshot["detected_name"]
        if snapshot.get("kuaishou_id"):
            meta["kuaishou_id"] = snapshot["kuaishou_id"]

        item: CredentialPoolItem | None = None
        if target_item_id is not None:
            existing_item = get_active(db, CredentialPoolItem, int(target_item_id))
            if existing_item is not None and existing_item.provider == snapshot["provider"]:
                merged_meta = dict(existing_item.meta or {})
                merged_meta.update(meta)
                existing_item.encrypted_payload = encrypt_json({"cookies": cookies})
                existing_item.meta = merged_meta
                existing_item.status = "active" if existing_item.is_active else "disabled"
                existing_item.last_error = None
                existing_item.last_checked_at = utcnow_naive()
                existing_item.updated_at = utcnow_naive()
                if snapshot.get("public_identifier") and not existing_item.public_identifier:
                    existing_item.public_identifier = snapshot["public_identifier"]
                db.commit()
                db.refresh(existing_item)
                item = existing_item

        if item is None:
            if snapshot.get("brand_id") is not None:
                from app.models.auth import Brand

                bid = int(snapshot["brand_id"])
                b_obj = get_active(db, Brand, bid)
                meta["brand_id"] = bid
                meta["brand_name"] = b_obj.name if b_obj else None
            item = create_pool_item(
                db,
                provider=snapshot["provider"],
                label=snapshot["label"],
                payload={"cookies": cookies},
                public_identifier=snapshot.get("public_identifier") or snapshot.get("nickname"),
                meta=meta,
                created_by=created_by,
            )

        with _QR_SESSIONS_LOCK:
            if session_id in _QR_SESSIONS:
                _QR_SESSIONS[session_id]["saved_item_id"] = item.id
                snapshot["saved_item_id"] = item.id

        if item.status == "active":
            handle_account_recovered(
                db,
                account_kind="kuaishou_dsp_web",
                account_id=item.id,
                label=item.label,
                brand_id=(item.meta or {}).get("brand_id"),
            )

    return {
        "session_id": snapshot["session_id"],
        "provider": snapshot["provider"],
        "label": snapshot["label"],
        "status": snapshot["status"],
        "qr_image_base64": snapshot.get("qr_image_base64"),
        "saved_item_id": snapshot.get("saved_item_id"),
        "error": snapshot.get("error"),
    }
