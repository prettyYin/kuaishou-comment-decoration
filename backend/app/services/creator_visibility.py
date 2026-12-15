from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from typing import Any

from fastapi import HTTPException, status
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.database as database_module
from app.core.crypto import decrypt_json, encrypt_json
from app.core.rbac import assert_brand_access
from app.models.auth import User
from app.models.base import utcnow_naive
from app.models.packaging import Material
from app.models.system import KuaishouOAuthAccount
from app.models.visibility import CreatorAccount, VisibilityLog

CP_USERINFO_URL = "https://cp.kuaishou.com/rest/cp/creator/pc/home/userInfo"
CP_VIDEO_DELETE_URL = "https://cp.kuaishou.com/rest/cp/works/v2/video/pc/delete"
ESP_PUSH_TO_PROFILE_URL = "https://niu.e.kuaishou.com/rest/esp/control-panel/photo/pushToProfile"
CP_LOGIN_URL = (
    "https://passport.kuaishou.com/pc/account/login/"
    "?sid=kuaishou.web.cp.api"
    "&callback=https%3A%2F%2Fcp.kuaishou.com%2Frest%2Finfra%2Fsts"
    "%3FfollowUrl%3Dhttps%253A%252F%252Fcp.kuaishou.com%252Fprofile"
    "%26setRootDomain%3Dtrue"
)

DEFAULT_CP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Referer": "https://cp.kuaishou.com/",
    "Origin": "https://cp.kuaishou.com",
}

MAX_BATCH_DELETE_COUNT = 50


def normalize_cookies(raw_cookies: Any) -> list[dict[str, Any]]:
    """Normalize raw cookie header string, JSON string, dict, or list into cookie dicts."""
    if isinstance(raw_cookies, str):
        stripped = raw_cookies.strip()
        if not stripped:
            raise ValueError("Cookie 内容不能为空")
        if stripped.startswith(("[", "{")):
            try:
                parsed = json.loads(stripped)
                return normalize_cookies(parsed)
            except json.JSONDecodeError:
                pass
        cookies: list[dict[str, Any]] = []
        for part in stripped.split(";"):
            seg = part.strip()
            if not seg or "=" not in seg:
                continue
            name, val = seg.split("=", 1)
            if name.strip():
                cookies.append(
                    {
                        "name": name.strip(),
                        "value": val.strip(),
                        "domain": ".kuaishou.com",
                        "path": "/",
                    }
                )
        if not cookies:
            raise ValueError("未能从 Cookie 字符串中解析出有效键值对")
        return cookies

    if isinstance(raw_cookies, dict):
        return [
            {
                "name": str(k).strip(),
                "value": str(v),
                "domain": ".kuaishou.com",
                "path": "/",
            }
            for k, v in raw_cookies.items()
            if str(k).strip()
        ]

    if isinstance(raw_cookies, list):
        result: list[dict[str, Any]] = []
        for item in raw_cookies:
            if isinstance(item, dict) and item.get("name"):
                result.append(
                    {
                        "name": str(item["name"]).strip(),
                        "value": str(item.get("value") or ""),
                        "domain": str(item.get("domain") or ".kuaishou.com"),
                        "path": str(item.get("path") or "/"),
                    }
                )
        if not result:
            raise ValueError("Cookie 列表中未包含有效条目")
        return result

    raise ValueError("不支持的 Cookie 格式")


def cookies_to_header(cookies_list: list[dict[str, Any]]) -> str:
    return "; ".join(
        f"{c['name']}={c['value']}"
        for c in cookies_list
        if isinstance(c, dict) and c.get("name")
    )


def _cookie_value(cookies_list: list[dict[str, Any]], name: str) -> str | None:
    for item in cookies_list:
        if isinstance(item, dict) and item.get("name") == name:
            val = str(item.get("value") or "").strip()
            if val:
                return val
    return None


def has_esp_cookie_in_account(account: CreatorAccount) -> bool:
    try:
        raw = decrypt_json(account.encrypted_cookies)
        cookies_list = normalize_cookies(raw)
    except Exception:
        return False
    return bool(
        _cookie_value(cookies_list, "kuaishou.ad.esp_ph")
        and _cookie_value(cookies_list, "kuaishou.ad.esp_st")
    )


def serialize_creator_account(account: CreatorAccount) -> dict[str, Any]:
    return {
        "id": account.id,
        "label": account.label,
        "kuaishou_uid": account.kuaishou_uid,
        "nickname": account.nickname,
        "avatar_url": account.avatar_url,
        "status": account.status,
        "brand_id": account.brand_id,
        "brand_name": account.brand_name,
        "oauth_account_id": account.oauth_account_id,
        "oauth_account_name": account.oauth_account_name,
        "advertiser_id": account.advertiser_id,
        "has_esp_cookie": has_esp_cookie_in_account(account),
        "last_checked_at": account.last_checked_at,
        "created_at": account.created_at,
        "updated_at": account.updated_at,
    }


def verify_creator_cookies(
    cookies_list: list[dict[str, Any]],
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    from app.services.session_guard import (
        AUTH_EXPIRED_TAG,
        is_web_auth_expired,
        merge_response_set_cookies,
    )

    cookie_header = cookies_to_header(cookies_list)
    if not cookie_header:
        return {
            "active": False,
            "auth_expired": True,
            "error": f"{AUTH_EXPIRED_TAG} Cookie 为空",
            "updated_cookies": cookies_list,
            "cookies_changed": False,
        }

    cp_ph = _cookie_value(cookies_list, "kuaishou.web.cp.api_ph") or ""
    headers = {
        **DEFAULT_CP_HEADERS,
        "Cookie": cookie_header,
        "Content-Type": "application/json",
    }
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        resp = client.post(
            CP_USERINFO_URL,
            headers=headers,
            json={"kuaishou.web.cp.api_ph": cp_ph},
        )
        if resp.status_code >= 500:
            return {
                "active": None,
                "auth_expired": False,
                "error": f"HTTP {resp.status_code}",
                "updated_cookies": cookies_list,
                "cookies_changed": False,
            }
        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = {}

        if is_web_auth_expired(resp.status_code, body, resp.text):
            return {
                "active": False,
                "auth_expired": True,
                "error": f"{AUTH_EXPIRED_TAG} {body.get('message') or body.get('error_msg') or 'Cookie 已失效'}",
                "updated_cookies": cookies_list,
                "cookies_changed": False,
            }

        if resp.status_code >= 400:
            return {
                "active": None,
                "auth_expired": False,
                "error": f"HTTP {resp.status_code}",
                "updated_cookies": cookies_list,
                "cookies_changed": False,
            }

        result_code = body.get("result")
        raw_data = body.get("data") or body.get("userInfo") or {}
        core = (
            raw_data.get("coreUserInfo")
            if isinstance(raw_data, dict) and isinstance(raw_data.get("coreUserInfo"), dict)
            else raw_data
        )
        if result_code == 1 or (isinstance(core, dict) and (core.get("userId") or core.get("id"))):
            merged_cookies, changed = merge_response_set_cookies(cookies_list, resp)
            uid = core.get("userId") or core.get("id") or core.get("eid")
            nickname = core.get("userName") or core.get("name") or core.get("nickname")
            avatar = core.get("headUrl") or core.get("avatar")
            return {
                "active": True,
                "auth_expired": False,
                "kuaishou_uid": str(uid) if uid is not None else None,
                "nickname": str(nickname)[:128] if nickname else None,
                "avatar_url": str(avatar)[:500] if avatar else None,
                "updated_cookies": merged_cookies,
                "cookies_changed": changed,
            }
        return {
            "active": False,
            "auth_expired": True,
            "error": f"{AUTH_EXPIRED_TAG} {body.get('message') or body.get('error_msg') or 'Cookie 已失效'}",
            "updated_cookies": cookies_list,
            "cookies_changed": False,
        }
    except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
        return {
            "active": None,
            "auth_expired": False,
            "error": str(exc),
            "updated_cookies": cookies_list,
            "cookies_changed": False,
        }
    except Exception as exc:
        return {
            "active": None,
            "auth_expired": False,
            "error": str(exc),
            "updated_cookies": cookies_list,
            "cookies_changed": False,
        }
    finally:
        if own_client:
            client.close()


def _validate_oauth_binding(
    db: Session,
    *,
    brand_id: int | None,
    oauth_account_id: int | None,
    advertiser_id: str | None,
) -> tuple[int | None, str | None]:
    cleaned_adv = str(advertiser_id).strip() if advertiser_id else None
    if oauth_account_id is None:
        return None, cleaned_adv

    oauth_acc = db.scalar(
        select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == oauth_account_id)
    )
    if oauth_acc is None:
        raise ValueError("关联的磁力金牛账户不存在")
    if brand_id is not None and oauth_acc.brand_id is not None and oauth_acc.brand_id != brand_id:
        raise ValueError("关联的磁力金牛账户与创作者账号所属品牌不一致")
    if not cleaned_adv and oauth_acc.primary_advertiser_id:
        cleaned_adv = str(oauth_acc.primary_advertiser_id).strip()
    return oauth_acc.id, cleaned_adv


def bind_creator_account_by_cookies(
    db: Session,
    *,
    label: str,
    raw_cookies: Any,
    created_by: int | None = None,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
    http_client: httpx.Client | None = None,
) -> CreatorAccount:
    cookies_list = normalize_cookies(raw_cookies)
    valid_oauth_id, valid_adv_id = _validate_oauth_binding(
        db,
        brand_id=brand_id,
        oauth_account_id=oauth_account_id,
        advertiser_id=advertiser_id,
    )
    check_res = verify_creator_cookies(cookies_list, http_client=http_client)
    now = utcnow_naive()
    account = CreatorAccount(
        label=label.strip(),
        kuaishou_uid=check_res.get("kuaishou_uid"),
        nickname=check_res.get("nickname"),
        avatar_url=check_res.get("avatar_url"),
        encrypted_cookies=encrypt_json(cookies_list),
        status="active" if check_res.get("active") else "expired",
        last_checked_at=now,
        created_by=created_by,
        brand_id=brand_id,
        oauth_account_id=valid_oauth_id,
        advertiser_id=valid_adv_id,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def update_creator_account(
    db: Session,
    account: CreatorAccount,
    *,
    label: str | None = None,
    raw_cookies: Any = None,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
    update_oauth: bool = False,
    updated_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> CreatorAccount:
    target_brand_id = brand_id if brand_id is not None else account.brand_id
    target_oauth_id = oauth_account_id if update_oauth else account.oauth_account_id
    target_adv_id = advertiser_id if update_oauth else account.advertiser_id

    valid_oauth_id, valid_adv_id = _validate_oauth_binding(
        db,
        brand_id=target_brand_id,
        oauth_account_id=target_oauth_id,
        advertiser_id=target_adv_id,
    )

    if label is not None and label.strip():
        account.label = label.strip()
    if brand_id is not None:
        account.brand_id = brand_id
    if update_oauth:
        account.oauth_account_id = valid_oauth_id
        account.advertiser_id = valid_adv_id
    if updated_by is not None:
        account.updated_by = updated_by

    recovered_cookies = False
    if raw_cookies is not None and str(raw_cookies).strip() != "":
        cookies_list = normalize_cookies(raw_cookies)
        check_res = verify_creator_cookies(cookies_list, http_client=http_client)
        updated_ck = check_res.get("updated_cookies") or cookies_list
        account.encrypted_cookies = encrypt_json(updated_ck)
        if check_res.get("active") is True:
            account.status = "active"
            recovered_cookies = True
        elif check_res.get("active") is False:
            account.status = "expired"
        account.last_checked_at = utcnow_naive()
        if check_res.get("kuaishou_uid"):
            account.kuaishou_uid = check_res["kuaishou_uid"]
        if check_res.get("nickname"):
            account.nickname = check_res["nickname"]
        if check_res.get("avatar_url"):
            account.avatar_url = check_res["avatar_url"]

    db.commit()
    db.refresh(account)
    if recovered_cookies and account.status == "active":
        from app.services.session_guard import handle_account_recovered

        handle_account_recovered(
            db,
            account_kind="creator_account",
            account_id=account.id,
            label=account.label,
            brand_id=account.brand_id,
        )
    return account


def check_creator_account_liveness(
    db: Session,
    account: CreatorAccount,
    *,
    http_client: httpx.Client | None = None,
    notify_on_change: bool = True,
) -> CreatorAccount:
    from app.services.session_guard import handle_account_expired, handle_account_recovered

    raw = decrypt_json(account.encrypted_cookies)
    cookies_list = normalize_cookies(raw)
    check_res = verify_creator_cookies(cookies_list, http_client=http_client)
    active_flag = check_res.get("active")
    account.last_checked_at = utcnow_naive()

    if active_flag is True:
        if check_res.get("cookies_changed") and check_res.get("updated_cookies"):
            account.encrypted_cookies = encrypt_json(check_res["updated_cookies"])
        account.status = "active"
        if check_res.get("kuaishou_uid"):
            account.kuaishou_uid = check_res["kuaishou_uid"]
        if check_res.get("nickname"):
            account.nickname = check_res["nickname"]
        if check_res.get("avatar_url"):
            account.avatar_url = check_res["avatar_url"]
        db.commit()
        db.refresh(account)
        if notify_on_change:
            handle_account_recovered(
                db,
                account_kind="creator_account",
                account_id=account.id,
                label=account.label,
                brand_id=account.brand_id,
            )
    elif active_flag is False:
        account.status = "expired"
        db.commit()
        db.refresh(account)
        if notify_on_change and check_res.get("auth_expired"):
            handle_account_expired(
                db,
                account_kind="creator_account",
                account_id=account.id,
                label=account.label,
                error_msg=str(check_res.get("error") or "快手创作者账号登录已过期"),
                brand_id=account.brand_id,
            )
    else:
        db.commit()
        db.refresh(account)

    return account


def _resolve_esp_web_credentials(
    db: Session,
    account_cookies_list: list[dict[str, Any]],
    *,
    oauth_account_id: int | None = None,
    brand_id: int | None = None,
    advertiser_id: str | None = None,
) -> list[tuple[str, str, Any | None]]:
    """Return prioritized (cookie_header, esp_ph, pool_item_or_none) candidates for niu.e.kuaishou.com."""
    from app.services import kuaishou_rename
    from app.services.credential_pool import (
        decrypt_pool_item_payload,
        select_dsp_web_pool_items,
    )

    candidates: list[tuple[str, str, Any | None]] = []
    acc_esp_ph = _cookie_value(account_cookies_list, "kuaishou.ad.esp_ph")
    acc_esp_st = _cookie_value(account_cookies_list, "kuaishou.ad.esp_st")
    if acc_esp_ph and acc_esp_st:
        header = cookies_to_header(account_cookies_list)
        if header:
            candidates.append((header, acc_esp_ph, None))

    for pool_item in select_dsp_web_pool_items(
        db,
        oauth_account_id=oauth_account_id,
        brand_id=brand_id,
        advertiser_id=advertiser_id,
    ):
        web_payload = decrypt_pool_item_payload(pool_item)
        if web_payload.get("endpoint"):
            continue
        esp_ph = kuaishou_rename._extract_cookie_value(web_payload, "kuaishou.ad.esp_ph")
        cookie_str = kuaishou_rename._extract_dsp_web_cookie(web_payload)
        candidates.append((cookie_str or "", esp_ph or "", pool_item))

    return candidates


def push_photo_to_profile(
    db: Session,
    photo_id: str,
    *,
    account_cookies_list: list[dict[str, Any]],
    advertiser_id: str | None = None,
    oauth_account_id: int | None = None,
    brand_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[bool, str | None]:
    """Call niu.e.kuaishou.com pushToProfile (idempotent). Returns (ok, error_message)."""
    from app.services.credential_pool import (
        decrypt_pool_item_payload,
        mark_pool_item_status,
        record_dsp_web_managed_advertiser,
    )
    from app.services.session_guard import (
        AUTH_EXPIRED_TAG,
        handle_account_expired,
        handle_account_recovered,
        is_auth_expired_error_text,
        is_web_auth_expired,
        merge_response_set_cookies,
    )

    candidates = _resolve_esp_web_credentials(
        db,
        account_cookies_list,
        oauth_account_id=oauth_account_id,
        brand_id=brand_id,
        advertiser_id=advertiser_id,
    )
    if not candidates:
        return False, "缺少磁力金牛网页 Cookie（kuaishou.ad.esp_ph），无法同步至个人主页"

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    errors: list[str] = []
    adv_str = str(advertiser_id).strip() if advertiser_id else ""

    try:
        for cookie_header, esp_ph, pool_item in candidates:
            if (
                pool_item is not None
                and pool_item.status == "error"
                and is_auth_expired_error_text(pool_item.last_error)
            ):
                errors.append(
                    f"{AUTH_EXPIRED_TAG} 磁力金牛网页后台账号「{pool_item.label}」登录已过期"
                )
                continue
            if not cookie_header or not esp_ph:
                errors.append(f"{AUTH_EXPIRED_TAG} 磁力金牛网页 Cookie 缺失")
                continue

            headers: dict[str, str] = {
                "Cookie": cookie_header,
                "Content-Type": "application/json",
                "Origin": "https://niu.e.kuaishou.com",
                "Referer": "https://niu.e.kuaishou.com/",
                "User-Agent": DEFAULT_CP_HEADERS["User-Agent"],
            }
            if adv_str:
                headers["account-id"] = adv_str

            url = f"{ESP_PUSH_TO_PROFILE_URL}?kuaishou.ad.esp_ph={esp_ph}"
            payload = {"photoIds": [str(photo_id).strip()]}
            try:
                resp = client.post(url, headers=headers, json=payload)
                body: dict[str, Any] = {}
                if resp.status_code < 400:
                    try:
                        parsed = resp.json()
                        if isinstance(parsed, dict):
                            body = parsed
                    except Exception:
                        body = {}

                if is_web_auth_expired(resp.status_code, body, resp.text):
                    err_msg = f"{AUTH_EXPIRED_TAG} 磁力金牛网页登录态已过期，请重新扫码"
                    if pool_item is not None:
                        mark_pool_item_status(db, pool_item, status="error", error=err_msg)
                        handle_account_expired(
                            db,
                            account_kind="kuaishou_dsp_web",
                            account_id=pool_item.id,
                            label=pool_item.label,
                            error_msg=err_msg,
                            brand_id=(pool_item.meta or {}).get("brand_id"),
                        )
                    errors.append(err_msg)
                    continue

                if resp.status_code >= 400:
                    errors.append(f"同步主页失败(HTTP {resp.status_code})")
                    continue

                if body.get("result") == 209 and isinstance(body.get("accountInfos"), list):
                    account_infos = [
                        info
                        for info in body["accountInfos"]
                        if isinstance(info, dict) and info.get("accountId")
                    ]
                    if account_infos:
                        chosen_aid = str(account_infos[0]["accountId"])
                        if adv_str and any(
                            str(info.get("accountId")) == adv_str for info in account_infos
                        ):
                            chosen_aid = adv_str
                        headers["account-id"] = chosen_aid
                        resp = client.post(url, headers=headers, json=payload)
                        if resp.status_code < 400:
                            body = resp.json()

                if body.get("result") == 1:
                    if pool_item is not None:
                        p_payload = decrypt_pool_item_payload(pool_item)
                        if isinstance(p_payload.get("cookies"), list):
                            merged_ck, ck_changed = merge_response_set_cookies(
                                p_payload["cookies"], resp
                            )
                            if ck_changed:
                                pool_item.encrypted_payload = encrypt_json({"cookies": merged_ck})
                        record_dsp_web_managed_advertiser(db, pool_item, adv_str)
                        was_err = pool_item.status != "active"
                        if was_err:
                            mark_pool_item_status(db, pool_item, status="active", error=None)
                            handle_account_recovered(
                                db,
                                account_kind="kuaishou_dsp_web",
                                account_id=pool_item.id,
                                label=pool_item.label,
                                brand_id=(pool_item.meta or {}).get("brand_id"),
                            )
                        else:
                            db.commit()
                    return True, None

                err_msg = str(
                    body.get("message") or body.get("msg") or body.get("error_msg") or "同步主页返回失败"
                )
                errors.append(f"同步主页失败: {err_msg}")
            except Exception as exc:
                errors.append(f"同步主页异常: {exc}")
    finally:
        if own_client:
            client.close()

    return False, "；".join(errors) if errors else "同步主页失败"


def resolve_work_id(
    db: Session,
    photo_id: str,
    *,
    cached_work_id: str | None = None,
    material: Material | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[str | None, str | None]:
    """Resolve numeric photo_id to 3x... workId via cached_work_id -> short_url 302 -> SandBase."""
    from app.services import sandbase as sandbase_svc

    clean_pid = str(photo_id).strip()
    if clean_pid.startswith("3x"):
        return clean_pid, None

    if cached_work_id and str(cached_work_id).strip().startswith("3x"):
        return str(cached_work_id).strip(), None

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        short_url = material.short_url if material is not None and material.short_url else None
        if not short_url:
            try:
                short_url, share_text = sandbase_svc.generate_share_short_url(
                    db, clean_pid, http_client=client
                )
                if material is not None and short_url:
                    material.short_url = short_url
                    if share_text:
                        material.share_text = share_text
                    material.short_url_fetched_at = utcnow_naive()
            except Exception as exc:
                return None, f"解析作品 ID 失败（获取短链异常：{exc}）"

        if not short_url:
            return None, "未能获取视频短链以解析 3x 作品 ID"

        try:
            redirect_resp = client.get(short_url, follow_redirects=False)
            location = redirect_resp.headers.get("location") or ""
            match = re.search(r"/photo/([0-9a-zA-Z_-]+)", location)
            if match:
                return match.group(1), None
            return None, f"短链跳转未包含作品 ID（status={redirect_resp.status_code}）"
        except Exception as exc:
            return None, f"短链跳转解析作品 ID 失败: {exc}"
    finally:
        if own_client:
            client.close()


def delete_single_cp_video(
    cookies_list: list[dict[str, Any]],
    work_id: str,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[bool, str | None, bool, list[dict[str, Any]], bool]:
    """Delete a video on cp.kuaishou.com. Returns (ok, err, auth_expired, updated_cookies, cookies_changed)."""
    from app.services.session_guard import (
        AUTH_EXPIRED_TAG,
        is_web_auth_expired,
        merge_response_set_cookies,
    )

    cookie_header = cookies_to_header(cookies_list)
    if not cookie_header:
        return False, f"{AUTH_EXPIRED_TAG} 创作者账号 Cookie 为空", True, cookies_list, False

    cp_ph = _cookie_value(cookies_list, "kuaishou.web.cp.api_ph") or ""
    headers = {
        **DEFAULT_CP_HEADERS,
        "Cookie": cookie_header,
        "Referer": "https://cp.kuaishou.com/article/manage/video",
        "Content-Type": "application/json",
    }
    payload = {
        "photoId": str(work_id).strip(),
        "kuaishou.web.cp.api_ph": cp_ph,
    }

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(CP_VIDEO_DELETE_URL, headers=headers, json=payload)
        body: dict[str, Any] = {}
        if resp.status_code < 400:
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:
                body = {}
        if is_web_auth_expired(resp.status_code, body, resp.text):
            return (
                False,
                f"{AUTH_EXPIRED_TAG} 快手创作者账号登录态已过期，请重新扫码",
                True,
                cookies_list,
                False,
            )
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}", False, cookies_list, False
        if body.get("result") == 1 or body.get("code") == 0 or body.get("success") is True:
            merged_ck, changed = merge_response_set_cookies(cookies_list, resp)
            return True, None, False, merged_ck, changed
        return (
            False,
            str(body.get("message") or body.get("error_msg") or "cp.kuaishou.com 删除失败"),
            False,
            cookies_list,
            False,
        )
    except Exception as exc:
        return False, str(exc), False, cookies_list, False
    finally:
        if own_client:
            client.close()


def _clean_unique_photo_ids(photo_ids: list[str]) -> list[str]:
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen:
            seen.add(pid)
            clean_ids.append(pid)
    if not clean_ids:
        raise ValueError("请至少选择一个视频素材 ID")
    if len(clean_ids) > MAX_BATCH_DELETE_COUNT:
        raise ValueError(f"单批最多支持 {MAX_BATCH_DELETE_COUNT} 条视频删除操作")
    return clean_ids


def _load_and_check_account_materials(
    db: Session,
    *,
    creator_account_id: int,
    clean_ids: list[str],
    current_user: User | None = None,
) -> tuple[CreatorAccount, dict[str, Material]]:
    account = db.scalar(
        select(CreatorAccount).where(CreatorAccount.id == creator_account_id)
    )
    if account is None:
        raise LookupError("创作者账号不存在")

    if current_user is not None:
        assert_brand_access(current_user, account.brand_id)

    existing_materials = {
        m.photo_id: m
        for m in db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
    }

    for pid in clean_ids:
        mat = existing_materials.get(pid)
        if mat is None:
            continue
        if current_user is not None:
            assert_brand_access(current_user, mat.brand_id)
        if (
            account.brand_id is not None
            and mat.brand_id is not None
            and mat.brand_id != account.brand_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"素材 {pid} 所属品牌与创作者账号不一致",
            )

    return account, existing_materials


def preview_batch_delete(
    db: Session,
    *,
    creator_account_id: int,
    photo_ids: list[str],
    current_user: User | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    clean_ids = _clean_unique_photo_ids(photo_ids)
    account, existing_materials = _load_and_check_account_materials(
        db,
        creator_account_id=creator_account_id,
        clean_ids=clean_ids,
        current_user=current_user,
    )

    cookies_list = normalize_cookies(decrypt_json(account.encrypted_cookies))
    has_esp_sync = len(_resolve_esp_web_credentials(db, cookies_list)) > 0

    numeric_ids = [pid for pid in clean_ids if not pid.startswith("3x")]
    meta_map: dict[str, dict[str, Any]] = {}
    if numeric_ids:
        from app.services import kuaishou_rename

        try:
            meta_map = kuaishou_rename.fetch_photo_metadata(
                db,
                numeric_ids,
                advertiser_id=account.advertiser_id,
                oauth_account_id=account.oauth_account_id,
                brand_id=account.brand_id,
                http_client=http_client,
            )
        except Exception:
            meta_map = {}

    items: list[dict[str, Any]] = []
    sync_and_delete_count = 0
    delete_only_count = 0
    skip_count = 0
    executable_count = 0

    for pid in clean_ids:
        mat = existing_materials.get(pid)
        meta = meta_map.get(pid) or {}
        photo_source = meta.get("photo_source")
        photo_status = meta.get("photo_status")
        photo_name = meta.get("photo_name") or (mat.photo_name if mat else None)
        cover_url = meta.get("cover_url") or (mat.cover_url if mat else None)
        work_id = pid if pid.startswith("3x") else meta.get("work_id")

        is_already_deleted = (
            photo_status == 14
            or (mat is not None and mat.visibility_status == "deleted")
        )
        if is_already_deleted:
            skip_count += 1
            items.append(
                {
                    "photo_id": pid,
                    "work_id": work_id,
                    "photo_name": photo_name,
                    "cover_url": cover_url,
                    "photo_source": photo_source,
                    "photo_status": photo_status,
                    "planned_action": "skip_deleted",
                    "planned_label": "已删除（自动跳过）",
                    "can_execute": False,
                    "note": "该视频已处于删除状态",
                }
            )
            continue

        if pid.startswith("3x") or str(photo_source or "") == "10":
            delete_only_count += 1
            executable_count += 1
            items.append(
                {
                    "photo_id": pid,
                    "work_id": work_id,
                    "photo_name": photo_name,
                    "cover_url": cover_url,
                    "photo_source": photo_source or "10",
                    "photo_status": photo_status,
                    "planned_action": "delete_only",
                    "planned_label": "直接从主页删除",
                    "can_execute": True,
                    "note": "个人主页来源，无需同步主页，直接调用创作者删除接口",
                }
            )
            continue

        sync_and_delete_count += 1
        can_exec = has_esp_sync
        if can_exec:
            executable_count += 1
        items.append(
            {
                "photo_id": pid,
                "work_id": work_id,
                "photo_name": photo_name,
                "cover_url": cover_url,
                "photo_source": photo_source,
                "photo_status": photo_status,
                "planned_action": "sync_and_delete",
                "planned_label": "先同步主页再删除",
                "can_execute": can_exec,
                "note": (
                    "本地上传来源：先同步至个人主页，再执行删除"
                    if can_exec
                    else "缺少磁力金牛网页 Cookie（kuaishou.ad.esp_ph），无法执行同步主页"
                ),
            }
        )

    return {
        "creator_account_id": account.id,
        "creator_account_label": account.label,
        "account_status": account.status,
        "has_esp_sync_capability": has_esp_sync,
        "total": len(clean_ids),
        "executable_count": executable_count,
        "sync_and_delete_count": sync_and_delete_count,
        "delete_only_count": delete_only_count,
        "skip_count": skip_count,
        "items": items,
        "_meta_map": meta_map,
        "_account": account,
        "_existing_materials": existing_materials,
        "_cookies_list": cookies_list,
    }


def batch_sync_and_delete(
    db: Session,
    *,
    creator_account_id: int,
    photo_ids: list[str],
    confirm_count: int,
    operator_id: int | None = None,
    current_user: User | None = None,
    http_client: httpx.Client | None = None,
    sleep_seconds: float = 0.5,
) -> dict[str, Any]:
    preview = preview_batch_delete(
        db,
        creator_account_id=creator_account_id,
        photo_ids=photo_ids,
        current_user=current_user,
        http_client=http_client,
    )
    executable_count = int(preview["executable_count"])
    if executable_count <= 0:
        raise ValueError("所选视频均已删除或缺少同步主页所需凭据，没有可执行的删除项")
    if confirm_count != executable_count:
        raise ValueError(
            f"确认数量（{confirm_count}）与实际待删除条数（{executable_count}）不一致，请重新核对"
        )

    account: CreatorAccount = preview["_account"]
    existing_materials: dict[str, Material] = preview["_existing_materials"]
    cookies_list: list[dict[str, Any]] = preview["_cookies_list"]

    results: list[dict[str, Any]] = []
    success_count = 0
    skipped_count = 0
    failed_count = 0
    executed_idx = 0

    for item in preview["items"]:
        pid = item["photo_id"]
        planned_action = item["planned_action"]
        mat = existing_materials.get(pid)

        if planned_action == "skip_deleted":
            skipped_count += 1
            results.append(
                {
                    "photo_id": pid,
                    "work_id": item.get("work_id"),
                    "action": planned_action,
                    "result_status": "skipped",
                    "visibility_status": mat.visibility_status if mat else "deleted",
                    "step_detail": "已删除，跳过",
                    "error_message": None,
                }
            )
            continue

        if not item.get("can_execute"):
            failed_count += 1
            err = item.get("note") or "无法执行删除"
            db.add(
                VisibilityLog(
                    material_id=mat.id if mat else None,
                    photo_id=pid,
                    creator_account_id=account.id,
                    action=planned_action,
                    result_status="failed",
                    error_message=err[:2000],
                    operator_id=operator_id,
                    created_by=operator_id,
                    brand_id=account.brand_id,
                    created_at=utcnow_naive(),
                )
            )
            results.append(
                {
                    "photo_id": pid,
                    "work_id": item.get("work_id"),
                    "action": planned_action,
                    "result_status": "failed",
                    "visibility_status": mat.visibility_status if mat else "unknown",
                    "step_detail": "前置检查未通过",
                    "error_message": err,
                }
            )
            continue

        if sleep_seconds > 0 and executed_idx > 0:
            time.sleep(sleep_seconds)
        executed_idx += 1

        if mat is None:
            mat = Material(
                photo_id=pid,
                photo_name=item.get("photo_name"),
                cover_url=item.get("cover_url"),
                advertiser_id=account.advertiser_id,
                oauth_account_id=account.oauth_account_id,
                creator_account_id=account.id,
                created_by=operator_id,
                brand_id=account.brand_id,
            )
            db.add(mat)
            db.flush()
            existing_materials[pid] = mat
        else:
            if not mat.photo_name and item.get("photo_name"):
                mat.photo_name = str(item["photo_name"])[:255]
            if not mat.cover_url and item.get("cover_url"):
                mat.cover_url = item["cover_url"]
            if not mat.advertiser_id and account.advertiser_id:
                mat.advertiser_id = account.advertiser_id
            if not mat.oauth_account_id and account.oauth_account_id:
                mat.oauth_account_id = account.oauth_account_id

        step_notes: list[str] = []
        if planned_action == "sync_and_delete":
            sync_ok, sync_err = push_photo_to_profile(
                db,
                pid,
                account_cookies_list=cookies_list,
                advertiser_id=mat.advertiser_id or account.advertiser_id,
                oauth_account_id=mat.oauth_account_id or account.oauth_account_id,
                brand_id=account.brand_id,
                http_client=http_client,
            )
            if not sync_ok:
                failed_count += 1
                err_msg = sync_err or "同步主页失败"
                db.add(
                    VisibilityLog(
                        material_id=mat.id,
                        photo_id=pid,
                        creator_account_id=account.id,
                        action=planned_action,
                        result_status="failed",
                        error_message=err_msg[:2000],
                        operator_id=operator_id,
                        created_by=operator_id,
                        brand_id=account.brand_id,
                        created_at=utcnow_naive(),
                    )
                )
                results.append(
                    {
                        "photo_id": pid,
                        "work_id": item.get("work_id"),
                        "action": planned_action,
                        "result_status": "failed",
                        "visibility_status": mat.visibility_status,
                        "step_detail": "同步主页失败",
                        "error_message": err_msg,
                    }
                )
                continue
            step_notes.append("同步主页成功")

        work_id, work_err = resolve_work_id(
            db,
            pid,
            cached_work_id=item.get("work_id"),
            material=mat,
            http_client=http_client,
        )
        if not work_id:
            failed_count += 1
            err_msg = work_err or "无法解析 3x 作品 ID"
            db.add(
                VisibilityLog(
                    material_id=mat.id,
                    photo_id=pid,
                    creator_account_id=account.id,
                    action=planned_action,
                    result_status="failed",
                    error_message=err_msg[:2000],
                    operator_id=operator_id,
                    created_by=operator_id,
                    brand_id=account.brand_id,
                    created_at=utcnow_naive(),
                )
            )
            results.append(
                {
                    "photo_id": pid,
                    "work_id": None,
                    "action": planned_action,
                    "result_status": "failed",
                    "visibility_status": mat.visibility_status,
                    "step_detail": "；".join(step_notes + ["解析作品 ID 失败"]),
                    "error_message": err_msg,
                }
            )
            continue

        del_ok, del_err, del_auth_expired, updated_ck, ck_changed = delete_single_cp_video(
            cookies_list, work_id, http_client=http_client
        )
        now = utcnow_naive()
        if del_ok:
            if ck_changed:
                cookies_list = updated_ck
                account.encrypted_cookies = encrypt_json(updated_ck)
            success_count += 1
            mat.visibility_status = "deleted"
            mat.visibility_updated_at = now
            mat.creator_account_id = account.id
            step_notes.append(f"删除成功 ({work_id})")
            detail_text = " → ".join(step_notes)
            db.add(
                VisibilityLog(
                    material_id=mat.id,
                    photo_id=pid,
                    creator_account_id=account.id,
                    action=planned_action,
                    result_status="success",
                    error_message=detail_text[:2000],
                    operator_id=operator_id,
                    created_by=operator_id,
                    brand_id=account.brand_id,
                    created_at=now,
                )
            )
            results.append(
                {
                    "photo_id": pid,
                    "work_id": work_id,
                    "action": planned_action,
                    "result_status": "success",
                    "visibility_status": "deleted",
                    "step_detail": detail_text,
                    "error_message": None,
                }
            )
        else:
            from app.services.session_guard import AUTH_EXPIRED_TAG, handle_account_expired

            failed_count += 1
            err_msg = del_err or "创作者平台删除失败"
            if del_auth_expired:
                if AUTH_EXPIRED_TAG not in err_msg:
                    err_msg = f"{AUTH_EXPIRED_TAG} {err_msg}"
                account.status = "expired"
                handle_account_expired(
                    db,
                    account_kind="creator_account",
                    account_id=account.id,
                    label=account.label,
                    error_msg=err_msg,
                    brand_id=account.brand_id,
                )
            step_notes.append(f"删除失败 ({work_id})")
            db.add(
                VisibilityLog(
                    material_id=mat.id,
                    photo_id=pid,
                    creator_account_id=account.id,
                    action=planned_action,
                    result_status="failed",
                    error_message=err_msg[:2000],
                    operator_id=operator_id,
                    created_by=operator_id,
                    brand_id=account.brand_id,
                    created_at=now,
                )
            )
            results.append(
                {
                    "photo_id": pid,
                    "work_id": work_id,
                    "action": planned_action,
                    "result_status": "failed",
                    "visibility_status": mat.visibility_status,
                    "step_detail": " → ".join(step_notes),
                    "error_message": err_msg,
                }
            )

    db.commit()
    return {
        "total": len(preview["items"]),
        "success_count": success_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "results": results,
    }


# ---------------- Playwright QR Login Session Manager ----------------

_QR_SESSIONS_LOCK = threading.Lock()
_QR_SESSIONS: dict[str, dict[str, Any]] = {}
QR_SESSION_TTL_SECONDS = 180


def _cleanup_expired_qr_sessions() -> None:
    now = time.time()
    with _QR_SESSIONS_LOCK:
        stale = [
            sid
            for sid, info in _QR_SESSIONS.items()
            if now - info.get("created_ts", 0) > QR_SESSION_TTL_SECONDS + 120
        ]
        for sid in stale:
            _QR_SESSIONS.pop(sid, None)


def _launch_qr_browser(playwright_obj: Any) -> Any:
    for ch in ("chrome", "msedge"):
        try:
            return playwright_obj.chromium.launch(headless=True, channel=ch)
        except Exception:
            continue
    return playwright_obj.chromium.launch(headless=True)


def _capture_cp_qr_and_wait(
    session_id: str,
    label: str,
    created_by: int | None,
    ready_event: threading.Event,
) -> None:
    """Background worker driving Playwright Chromium for cp.kuaishou.com QR login."""
    from playwright.sync_api import sync_playwright
    from app.services.credential_pool import _extract_qr_data_url

    try:
        with sync_playwright() as p:
            browser = _launch_qr_browser(p)
            context = browser.new_context(
                viewport={"width": 1280, "height": 840},
                device_scale_factor=2,
            )
            page = context.new_page()
            try:
                page.goto(CP_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)

                for text in ("立即登录", "登录"):
                    try:
                        btn = page.locator(f"text={text}").first
                        if btn.is_visible(timeout=800):
                            btn.click(timeout=1500)
                            page.wait_for_timeout(1000)
                            break
                    except Exception:
                        continue

                for qr_tab_text in ("扫码登录", "二维码登录"):
                    try:
                        tab = page.locator(f"text={qr_tab_text}").first
                        if tab.is_visible(timeout=1000):
                            tab.click(timeout=1500)
                            page.wait_for_timeout(1200)
                            break
                    except Exception:
                        continue

                qr_b64: str | None = None
                for _ in range(12):
                    qr_b64 = _extract_qr_data_url(page)
                    if qr_b64:
                        break
                    page.wait_for_timeout(500)

                if not qr_b64:
                    with _QR_SESSIONS_LOCK:
                        if session_id in _QR_SESSIONS:
                            _QR_SESSIONS[session_id]["status"] = "failed"
                            _QR_SESSIONS[session_id]["message"] = "未能获取到登录二维码，请稍后重试"
                    ready_event.set()
                    return

                with _QR_SESSIONS_LOCK:
                    if session_id in _QR_SESSIONS:
                        _QR_SESSIONS[session_id]["qr_base64"] = qr_b64
                ready_event.set()

                deadline = time.time() + QR_SESSION_TTL_SECONDS
                login_cookie_keys = {
                    "passToken",
                    "kuaishou.server.web_st",
                    "kuaishou.web.cp.api_st",
                }
                while time.time() < deadline:
                    cookies = context.cookies()
                    cookie_names = {c.get("name") for c in cookies}
                    if login_cookie_keys & cookie_names:
                        has_cp_ph = any(
                            c.get("name") == "kuaishou.web.cp.api_ph" and c.get("value")
                            for c in cookies
                        )
                        if not has_cp_ph:
                            try:
                                page.wait_for_timeout(2000)
                                cookies = context.cookies()
                                if not any(
                                    c.get("name") == "kuaishou.web.cp.api_ph" and c.get("value")
                                    for c in cookies
                                ):
                                    page.goto(
                                        "https://cp.kuaishou.com/profile",
                                        wait_until="domcontentloaded",
                                        timeout=20000,
                                    )
                                    page.wait_for_timeout(2000)
                                    cookies = context.cookies()
                            except Exception:
                                pass
                        db = database_module.SessionLocal()
                        try:
                            with _QR_SESSIONS_LOCK:
                                session_info = dict(_QR_SESSIONS.get(session_id, {}))
                            target_acc_id = session_info.get("target_account_id")
                            acc: CreatorAccount | None = None
                            if target_acc_id is not None:
                                existing_acc = db.scalar(
                                    select(CreatorAccount).where(
                                        CreatorAccount.id == int(target_acc_id)
                                    )
                                )
                                if existing_acc is not None:
                                    acc = update_creator_account(
                                        db,
                                        existing_acc,
                                        raw_cookies=cookies,
                                        updated_by=created_by,
                                    )
                            if acc is None:
                                acc = bind_creator_account_by_cookies(
                                    db,
                                    label=label,
                                    raw_cookies=cookies,
                                    created_by=created_by,
                                    brand_id=session_info.get("brand_id"),
                                    oauth_account_id=session_info.get("oauth_account_id"),
                                    advertiser_id=session_info.get("advertiser_id"),
                                )
                            with _QR_SESSIONS_LOCK:
                                if session_id in _QR_SESSIONS:
                                    _QR_SESSIONS[session_id]["status"] = "success"
                                    _QR_SESSIONS[session_id]["account_id"] = acc.id
                                    _QR_SESSIONS[session_id]["message"] = "扫码登录成功"
                        finally:
                            db.close()
                        return
                    page.wait_for_timeout(1500)

                with _QR_SESSIONS_LOCK:
                    if session_id in _QR_SESSIONS:
                        _QR_SESSIONS[session_id]["status"] = "expired"
                        _QR_SESSIONS[session_id]["message"] = "二维码已过期，请刷新重试"
            finally:
                context.close()
                browser.close()
    except Exception as exc:
        with _QR_SESSIONS_LOCK:
            if session_id in _QR_SESSIONS:
                _QR_SESSIONS[session_id]["status"] = "failed"
                _QR_SESSIONS[session_id]["message"] = f"获取二维码失败: {exc}"
        ready_event.set()


def start_qr_session(
    label: str = "快手创作者号",
    *,
    created_by: int | None = None,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
    target_account_id: int | None = None,
) -> dict[str, Any]:
    _cleanup_expired_qr_sessions()
    session_id = uuid.uuid4().hex
    ready_event = threading.Event()

    with _QR_SESSIONS_LOCK:
        _QR_SESSIONS[session_id] = {
            "session_id": session_id,
            "label": label,
            "brand_id": brand_id,
            "oauth_account_id": oauth_account_id,
            "advertiser_id": advertiser_id,
            "target_account_id": target_account_id,
            "status": "pending",
            "qr_base64": "",
            "message": "正在获取登录二维码...",
            "account_id": None,
            "created_ts": time.time(),
        }

    thread = threading.Thread(
        target=_capture_cp_qr_and_wait,
        args=(session_id, label, created_by, ready_event),
        daemon=True,
    )
    thread.start()
    ready_event.wait(timeout=25.0)

    with _QR_SESSIONS_LOCK:
        state = dict(_QR_SESSIONS.get(session_id, {}))

    if state.get("status") == "failed" and not state.get("qr_base64"):
        raise RuntimeError(state.get("message") or "无法启动扫码登录会话")

    return {
        "session_id": session_id,
        "qr_base64": state.get("qr_base64", ""),
        "status": state.get("status", "pending"),
        "message": state.get("message"),
    }


def poll_qr_session(db: Session, session_id: str) -> dict[str, Any]:
    with _QR_SESSIONS_LOCK:
        state = dict(_QR_SESSIONS.get(session_id) or {})

    if not state:
        raise LookupError("扫码会话不存在或已清理")

    account: CreatorAccount | None = None
    if state.get("account_id"):
        account = db.scalar(
            select(CreatorAccount).where(CreatorAccount.id == state["account_id"])
        )

    return {
        "session_id": session_id,
        "status": state.get("status", "pending"),
        "message": state.get("message"),
        "account": account,
        "brand_id": state.get("brand_id"),
    }
