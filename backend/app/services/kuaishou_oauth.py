from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_json, decrypt_str, encrypt_json, encrypt_str, mask_secret
from app.database import get_active
from app.models.auth import Brand
from app.models.base import utcnow_naive
from app.models.system import ExternalCredential, KuaishouOAuthAccount
from app.schemas.system import CredentialProvider, CredentialStatusItem

KUAISHOU_TOKEN_URL = "https://ad.e.kuaishou.com/rest/openapi/oauth2/authorize/access_token"
KUAISHOU_REFRESH_URL = "https://ad.e.kuaishou.com/rest/openapi/oauth2/authorize/refresh_token"
KUAISHOU_APPROVAL_LIST_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/oauth2/authorize/approval/list"
)
KUAISHOU_ESP_QUALIFICATION_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/v1/account/qualification/info"
)
KUAISHOU_DSP_ADVERTISER_INFO_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/v1/advertiser/info"
)

DEFAULT_ACCESS_TOKEN_TTL_SEC = 86400
DEFAULT_REFRESH_TOKEN_TTL_SEC = 30 * 86400

PROVIDER_LABELS: dict[CredentialProvider, str] = {
    "kuaishou_open": "磁力引擎开放平台应用",
    "kuaishou_dsp_web": "磁力金牛网页后台账号",
    "sandbase": "SandBase 数据服务",
    "yunyeka": "嗨创评论包装平台",
}


def get_credential_record(db: Session, provider: str) -> ExternalCredential | None:
    return db.scalar(
        select(ExternalCredential).where(ExternalCredential.provider == provider)
    )


def get_decrypted_credential(
    db: Session, provider: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    record = get_credential_record(db, provider)
    if record is None:
        return {}, {}
    payload = decrypt_json(record.encrypted_payload)
    if not isinstance(payload, dict):
        payload = {}
    return payload, dict(record.meta or {})


def save_encrypted_credential(
    db: Session,
    *,
    provider: str,
    payload: dict[str, Any],
    meta: dict[str, Any] | None = None,
    updated_by: int | None = None,
    merge_existing: bool = True,
) -> ExternalCredential:
    record = db.scalar(
        select(ExternalCredential)
        .execution_options(include_deleted=True)
        .where(ExternalCredential.provider == provider)
    )
    final_payload: dict[str, Any] = {}
    final_meta: dict[str, Any] = {}

    if record is not None and record.deleted_at is None and merge_existing:
        try:
            existing_payload = decrypt_json(record.encrypted_payload)
            if isinstance(existing_payload, dict):
                final_payload.update(existing_payload)
        except Exception:
            pass
        if isinstance(record.meta, dict):
            final_meta.update(record.meta)

    for k, v in payload.items():
        if v is not None and v != "":
            final_payload[k] = v

    if meta:
        for k, v in meta.items():
            if v is not None:
                final_meta[k] = v

    for public_key in ("app_id", "advertiser_id", "note"):
        if public_key in final_payload:
            final_meta[public_key] = final_payload[public_key]

    encrypted = encrypt_json(final_payload)
    now = utcnow_naive()
    if record is None:
        record = ExternalCredential(
            provider=provider,
            encrypted_payload=encrypted,
            meta=final_meta,
            created_by=updated_by,
            updated_by=updated_by,
            updated_at=now,
        )
        db.add(record)
    else:
        if record.deleted_at is not None:
            record.deleted_at = None
            record.deleted_by = None
            record.created_by = updated_by
        record.encrypted_payload = encrypted
        record.meta = final_meta
        record.updated_by = updated_by
        record.updated_at = now

    db.commit()
    db.refresh(record)
    return record


def clear_credential(
    db: Session, provider: str, *, deleted_by: int | None = None
) -> bool:
    from app.models.base import mark_soft_deleted

    record = get_credential_record(db, provider)
    if record is None:
        return False
    mark_soft_deleted(record, deleted_by, utcnow_naive())
    db.commit()
    return True


def list_masked_credentials(db: Session) -> list[CredentialStatusItem]:
    records = {
        rec.provider: rec
        for rec in db.scalars(select(ExternalCredential)).all()
    }
    items: list[CredentialStatusItem] = []
    for provider, label in PROVIDER_LABELS.items():
        rec = records.get(provider)
        if rec is None:
            items.append(
                CredentialStatusItem(
                    provider=provider,
                    label=label,
                    configured=False,
                    masked_summary={},
                    meta={},
                    updated_at=None,
                )
            )
            continue

        masked_summary: dict[str, str] = {}
        configured = False
        try:
            decrypted = decrypt_json(rec.encrypted_payload)
            if isinstance(decrypted, dict):
                configured = any(bool(v) for v in decrypted.values())
                for k, v in decrypted.items():
                    if v is None or v == "":
                        continue
                    s_val = str(v)
                    if k in ("app_id", "advertiser_id"):
                        masked_summary[k] = s_val
                    else:
                        masked_summary[k] = mask_secret(s_val)
        except Exception:
            masked_summary = {"error": "decrypt_failed"}

        items.append(
            CredentialStatusItem(
                provider=provider,
                label=label,
                configured=configured,
                masked_summary=masked_summary,
                meta=dict(rec.meta or {}),
                updated_at=rec.updated_at,
            )
        )
    return items


def _parse_app_id(raw: int | str | None) -> int:
    if raw is None or str(raw).strip() == "":
        raise ValueError("请先配置磁力引擎开放平台 APP ID")
    return int(str(raw).strip())


def _get_global_app_creds(
    db: Session,
    *,
    app_id: int | str | None = None,
    secret: str | None = None,
) -> tuple[int, str]:
    existing_payload, existing_meta = get_decrypted_credential(db, "kuaishou_open")
    resolved_app_id = _parse_app_id(
        app_id or existing_payload.get("app_id") or existing_meta.get("app_id")
    )
    resolved_secret = secret or existing_payload.get("secret") or existing_payload.get("app_secret")
    if not resolved_secret:
        raise ValueError("请先配置磁力引擎开放平台 APP Secret")
    return resolved_app_id, str(resolved_secret)


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _extract_oauth_result(
    resp_data: dict[str, Any], fallback_advertiser_id: Any = None
) -> tuple[str, str | None, str | None, datetime, datetime]:
    data = resp_data.get("data") or {}
    access_token = data.get("access_token")
    if not access_token:
        raise ValueError("快手 OAuth 响应中缺少 access_token")

    refresh_token = data.get("refresh_token")
    advertiser_id = (
        data.get("advertiser_id")
        or (data.get("advertiser_ids") or [None])[0]
        or fallback_advertiser_id
    )
    adv_str = str(advertiser_id) if advertiser_id is not None else None

    now = utcnow_naive()
    expires_in = int(data.get("access_token_expires_in") or data.get("expires_in") or DEFAULT_ACCESS_TOKEN_TTL_SEC)
    refresh_expires_in = int(data.get("refresh_token_expires_in") or DEFAULT_REFRESH_TOKEN_TTL_SEC)

    token_expires_at = now + timedelta(seconds=expires_in)
    refresh_expires_at = now + timedelta(seconds=refresh_expires_in)
    return access_token, refresh_token, adv_str, token_expires_at, refresh_expires_at


def _fetch_approval_advertisers(
    *,
    app_id: int,
    secret: str,
    access_token: str,
    http_client: httpx.Client | None = None,
) -> list[str]:
    advertiser_ids: list[str] = []
    seen: set[str] = set()
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        page_no = 1
        while page_no <= 200:
            if page_no > 1 and http_client is None:
                time.sleep(0.4)
            body: dict[str, Any] | None = None
            for attempt in range(3):
                resp = client.post(
                    KUAISHOU_APPROVAL_LIST_URL,
                    json={
                        "app_id": app_id,
                        "secret": secret,
                        "access_token": access_token,
                        "page_no": page_no,
                        "page_size": 200,
                    },
                )
                if resp.status_code >= 400:
                    body = None
                    break
                parsed = resp.json()
                if parsed.get("code") == 400001 and attempt < 2:
                    if http_client is None:
                        time.sleep(0.8 * (attempt + 1))
                    continue
                body = parsed
                break

            if not body or body.get("code") not in (0, 1):
                break
            data = body.get("data") or {}
            raw_list = (
                data.get("details")
                or data.get("list")
                or data.get("advertiser_ids")
                or data.get("items")
                or []
            )
            if not isinstance(raw_list, list) or not raw_list:
                break
            for entry in raw_list:
                if isinstance(entry, dict):
                    val = entry.get("advertiser_id") or entry.get("id") or entry.get("user_id")
                else:
                    val = entry
                if val is not None and str(val).strip():
                    s_val = str(val).strip()
                    if s_val not in seen:
                        seen.add(s_val)
                        advertiser_ids.append(s_val)
            if data.get("isEnd") is True:
                break
            page_no += 1
    except Exception:
        pass
    finally:
        if own_client:
            client.close()
    return advertiser_ids


def _fetch_single_advertiser_profile(
    client: httpx.Client,
    access_token: str,
    advertiser_id: str,
) -> tuple[dict[str, str | None] | None, bool]:
    if not advertiser_id or not advertiser_id.isdigit():
        return None, False
    adv_int = int(advertiser_id)
    headers = {"Access-Token": access_token, "Content-Type": "application/json"}
    esp_unauthorized = False

    # Primary: ESP qualification info endpoint
    try:
        resp = client.post(
            KUAISHOU_ESP_QUALIFICATION_URL,
            headers=headers,
            json={"advertiser_id": adv_int},
        )
        if resp.status_code < 400:
            body = resp.json()
            if body.get("code") == 0:
                data = body.get("data") or {}
                user_name = str(data.get("user_name") or "").strip() or None
                company_name = str(data.get("company_name") or "").strip() or None
                resolved_name = user_name or company_name
                if resolved_name or company_name:
                    return (
                        {
                            "advertiser_name": resolved_name,
                            "company_name": company_name,
                        },
                        False,
                    )
            elif body.get("code") == 401000:
                msg = str(body.get("message") or "")
                if "不在token账户管理下" in msg or "token" in msg.lower():
                    esp_unauthorized = True
    except Exception:
        pass

    # Fallback: DSP advertiser info endpoint
    try:
        resp = client.post(
            KUAISHOU_DSP_ADVERTISER_INFO_URL,
            headers=headers,
            json={"advertiser_id": adv_int},
        )
        if resp.status_code < 400:
            body = resp.json()
            if body.get("code") == 0:
                data = body.get("data") or {}
                user_name = str(data.get("user_name") or "").strip() or None
                company_name = (
                    str(data.get("corporation_name") or data.get("company_name") or "").strip()
                    or None
                )
                resolved_name = user_name or company_name
                if resolved_name or company_name:
                    return (
                        {
                            "advertiser_name": resolved_name,
                            "company_name": company_name,
                        },
                        False,
                    )
    except Exception:
        pass

    return None, esp_unauthorized


def _fetch_advertiser_profiles_with_stats(
    *,
    access_token: str,
    advertiser_ids: list[str],
    existing_profiles: dict[str, Any] | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[dict[str, dict[str, str | None]], int]:
    merged: dict[str, dict[str, str | None]] = {}
    if isinstance(existing_profiles, dict):
        for k, v in existing_profiles.items():
            if isinstance(v, dict):
                merged[str(k)] = {
                    "advertiser_name": v.get("advertiser_name") or None,
                    "company_name": v.get("company_name") or None,
                }
    if not advertiser_ids:
        return merged, 0

    unauthorized_count = 0
    if http_client is not None:
        for aid in advertiser_ids:
            prof, unauth = _fetch_single_advertiser_profile(http_client, access_token, str(aid))
            if prof is not None:
                merged[str(aid)] = prof
            elif unauth:
                unauthorized_count += 1
        return merged, unauthorized_count

    with httpx.Client(timeout=8.0) as shared_client:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                str(aid): pool.submit(
                    _fetch_single_advertiser_profile, shared_client, access_token, str(aid)
                )
                for aid in advertiser_ids
            }
            for aid, fut in futures.items():
                try:
                    prof, unauth = fut.result()
                    if prof is not None:
                        merged[aid] = prof
                    elif unauth:
                        unauthorized_count += 1
                except Exception:
                    pass
    return merged, unauthorized_count


def _fetch_advertiser_profiles(
    *,
    access_token: str,
    advertiser_ids: list[str],
    existing_profiles: dict[str, Any] | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, dict[str, str | None]]:
    profiles, _ = _fetch_advertiser_profiles_with_stats(
        access_token=access_token,
        advertiser_ids=advertiser_ids,
        existing_profiles=existing_profiles,
        http_client=http_client,
    )
    return profiles


def serialize_oauth_account(db: Session, acc: KuaishouOAuthAccount) -> dict[str, Any]:
    brand_name = None
    if acc.brand_id is not None:
        brand = get_active(db, Brand, acc.brand_id)
        if brand is not None:
            brand_name = brand.name
    adv_list = [str(x) for x in (acc.advertiser_ids or []) if x is not None]
    profiles = acc.advertiser_profiles if isinstance(acc.advertiser_profiles, dict) else {}
    advertisers: list[dict[str, str | None]] = []
    for aid in adv_list:
        prof = profiles.get(aid) if isinstance(profiles.get(aid), dict) else {}
        advertisers.append(
            {
                "advertiser_id": aid,
                "advertiser_name": prof.get("advertiser_name") or None,
                "company_name": prof.get("company_name") or None,
            }
        )
    next_refresh_at = (
        acc.access_token_expires_at - timedelta(hours=2)
        if acc.access_token_expires_at is not None
        else None
    )
    return {
        "id": acc.id,
        "account_name": acc.account_name,
        "brand_id": acc.brand_id,
        "brand_name": brand_name,
        "advertiser_ids": adv_list,
        "advertisers": advertisers,
        "advertiser_count": len(adv_list),
        "primary_advertiser_id": acc.primary_advertiser_id or (adv_list[0] if adv_list else None),
        "status": acc.status,
        "access_token_expires_at": acc.access_token_expires_at,
        "refresh_token_expires_at": acc.refresh_token_expires_at,
        "next_auto_refresh_at": next_refresh_at,
        "last_refreshed_at": acc.last_refreshed_at,
        "last_synced_at": acc.last_synced_at,
        "last_error": acc.last_error,
        "created_at": acc.created_at,
        "updated_at": acc.updated_at,
    }


def list_oauth_accounts(
    db: Session, *, brand_id: int | None = None
) -> list[dict[str, Any]]:
    stmt = select(KuaishouOAuthAccount).order_by(KuaishouOAuthAccount.id.asc())
    if brand_id is not None:
        stmt = stmt.where(KuaishouOAuthAccount.brand_id == brand_id)
    rows = list(db.scalars(stmt).all())
    return [serialize_oauth_account(db, r) for r in rows]


def bind_oauth_account(
    db: Session,
    *,
    account_name: str,
    auth_code: str,
    brand_id: int | None = None,
    created_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> KuaishouOAuthAccount:
    app_id, secret = _get_global_app_creds(db)
    req_body = {
        "app_id": app_id,
        "secret": secret,
        "auth_code": auth_code.strip(),
    }

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(KUAISHOU_TOKEN_URL, json=req_body)
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") != 0:
            raise ValueError(
                f"快手授权换取失败 (code={body.get('code')}): {body.get('message', '未知错误')}"
            )
        access_token, refresh_token, adv_str, token_exp, refresh_exp = _extract_oauth_result(body)
        adv_list = _fetch_approval_advertisers(
            app_id=app_id,
            secret=secret,
            access_token=access_token,
            http_client=client,
        )
    finally:
        if own_client:
            client.close()

    if adv_str and adv_str not in adv_list:
        adv_list.insert(0, adv_str)

    profiles = _fetch_advertiser_profiles(
        access_token=access_token,
        advertiser_ids=adv_list,
        http_client=http_client,
    )

    now = utcnow_naive()
    acc = KuaishouOAuthAccount(
        account_name=(account_name or "").strip() or f"快手授权账户",
        brand_id=brand_id,
        encrypted_access_token=encrypt_str(access_token),
        encrypted_refresh_token=encrypt_str(refresh_token or ""),
        access_token_expires_at=token_exp,
        refresh_token_expires_at=refresh_exp,
        advertiser_ids=adv_list,
        advertiser_profiles=profiles,
        primary_advertiser_id=adv_list[0] if adv_list else adv_str,
        status="valid",
        last_refreshed_at=now,
        last_synced_at=now,
        last_error=None,
        created_by=created_by,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def sync_account_advertisers(
    db: Session,
    account: KuaishouOAuthAccount,
    *,
    http_client: httpx.Client | None = None,
) -> KuaishouOAuthAccount:
    app_id, secret = _get_global_app_creds(db)
    access_token = decrypt_str(account.encrypted_access_token)
    adv_list = _fetch_approval_advertisers(
        app_id=app_id,
        secret=secret,
        access_token=access_token,
        http_client=http_client,
    )
    if adv_list:
        account.advertiser_ids = adv_list
        if not account.primary_advertiser_id or account.primary_advertiser_id not in adv_list:
            account.primary_advertiser_id = adv_list[0]
    target_ids = [str(x) for x in (account.advertiser_ids or []) if x is not None]
    profiles, unauthorized_count = _fetch_advertiser_profiles_with_stats(
        access_token=access_token,
        advertiser_ids=target_ids,
        existing_profiles=account.advertiser_profiles,
        http_client=http_client,
    )
    account.advertiser_profiles = profiles
    if not adv_list and target_ids and unauthorized_count > 0:
        err_msg = (
            f"检测到 {unauthorized_count}/{len(target_ids)} 个广告主返回权限异常(401000)，"
            "且授权列表为空——当前 Token 可能已在外部重新授权而被顶替失效，请点击「编辑」重新粘贴最新 auth_code 授权"
        )
        account.last_error = err_msg
        from app.services.session_guard import handle_account_expired

        handle_account_expired(
            db,
            account_kind="kuaishou_oauth",
            account_id=account.id,
            label=account.account_name,
            error_msg=err_msg,
            brand_id=account.brand_id,
        )
    elif (adv_list or unauthorized_count == 0) and account.status != "expired":
        account.last_error = None
    account.last_synced_at = utcnow_naive()
    db.commit()
    db.refresh(account)
    return account


_UNSET = object()


def update_oauth_account(
    db: Session,
    account: KuaishouOAuthAccount,
    *,
    account_name: str | None = None,
    brand_id: Any = _UNSET,
    auth_code: str | None = None,
    updated_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> KuaishouOAuthAccount:
    if account_name is not None and account_name.strip():
        account.account_name = account_name.strip()
    if brand_id is not _UNSET:
        account.brand_id = brand_id

    if auth_code is not None and auth_code.strip():
        app_id, secret = _get_global_app_creds(db)
        own_client = http_client is None
        client = http_client or httpx.Client(timeout=20.0)
        try:
            resp = client.post(
                KUAISHOU_TOKEN_URL,
                json={
                    "app_id": app_id,
                    "secret": secret,
                    "auth_code": auth_code.strip(),
                },
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise ValueError(
                    f"快手授权换取失败 (code={body.get('code')}): {body.get('message', '未知错误')}"
                )
            access_token, refresh_token, adv_str, token_exp, refresh_exp = _extract_oauth_result(body)
            adv_list = _fetch_approval_advertisers(
                app_id=app_id,
                secret=secret,
                access_token=access_token,
                http_client=client,
            )
        finally:
            if own_client:
                client.close()

        if adv_str and adv_str not in adv_list:
            adv_list.insert(0, adv_str)
        profiles = _fetch_advertiser_profiles(
            access_token=access_token,
            advertiser_ids=adv_list,
            existing_profiles=account.advertiser_profiles,
            http_client=http_client,
        )
        now = utcnow_naive()
        account.encrypted_access_token = encrypt_str(access_token)
        if refresh_token:
            account.encrypted_refresh_token = encrypt_str(refresh_token)
        account.access_token_expires_at = token_exp
        account.refresh_token_expires_at = refresh_exp
        account.advertiser_ids = adv_list
        account.advertiser_profiles = profiles
        if adv_list:
            account.primary_advertiser_id = adv_list[0]
        account.status = "valid"
        account.last_refreshed_at = now
        account.last_synced_at = now
        account.last_error = None

    if updated_by is not None:
        account.updated_by = updated_by
    account.updated_at = utcnow_naive()
    db.commit()
    db.refresh(account)
    if auth_code is not None and auth_code.strip():
        from app.services.session_guard import handle_account_recovered

        handle_account_recovered(
            db,
            account_kind="kuaishou_oauth",
            account_id=account.id,
            label=account.account_name,
            brand_id=account.brand_id,
        )
    return account


def refresh_oauth_account(
    db: Session,
    account: KuaishouOAuthAccount,
    *,
    http_client: httpx.Client | None = None,
) -> KuaishouOAuthAccount:
    app_id, secret = _get_global_app_creds(db)
    refresh_tok = decrypt_str(account.encrypted_refresh_token)
    if not refresh_tok:
        account.status = "expired"
        account.last_error = "缺少 refresh_token，请重新扫码授权"
        db.commit()
        from app.services.session_guard import handle_account_expired

        handle_account_expired(
            db,
            account_kind="kuaishou_oauth",
            account_id=account.id,
            label=account.account_name,
            error_msg=account.last_error,
            brand_id=account.brand_id,
        )
        raise ValueError(account.last_error)

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(
            KUAISHOU_REFRESH_URL,
            json={
                "app_id": app_id,
                "secret": secret,
                "refresh_token": refresh_tok,
            },
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") != 0:
            err_msg = f"Token 刷新失败 (code={body.get('code')}): {body.get('message', '未知错误')}"
            account.status = "expired"
            account.last_error = err_msg
            db.commit()
            from app.services.session_guard import handle_account_expired

            handle_account_expired(
                db,
                account_kind="kuaishou_oauth",
                account_id=account.id,
                label=account.account_name,
                error_msg=err_msg,
                brand_id=account.brand_id,
            )
            raise ValueError(err_msg)

        access_token, new_refresh, adv_str, token_exp, refresh_exp = _extract_oauth_result(
            body, fallback_advertiser_id=account.primary_advertiser_id
        )
    finally:
        if own_client:
            client.close()

    now = utcnow_naive()
    account.encrypted_access_token = encrypt_str(access_token)
    if new_refresh:
        account.encrypted_refresh_token = encrypt_str(new_refresh)
    account.access_token_expires_at = token_exp
    account.refresh_token_expires_at = refresh_exp
    if adv_str and adv_str not in (account.advertiser_ids or []):
        account.advertiser_ids = [adv_str, *(account.advertiser_ids or [])]
    if adv_str and not account.primary_advertiser_id:
        account.primary_advertiser_id = adv_str
    account.status = "valid"
    account.last_refreshed_at = now
    account.last_error = None
    db.commit()
    db.refresh(account)
    from app.services.session_guard import handle_account_recovered

    handle_account_recovered(
        db,
        account_kind="kuaishou_oauth",
        account_id=account.id,
        label=account.account_name,
        brand_id=account.brand_id,
    )
    return account


def auto_refresh_expiring_accounts(
    db: Session,
    *,
    threshold_minutes: int = 120,
    http_client: httpx.Client | None = None,
) -> dict[str, int]:
    from app.services.session_guard import handle_account_expired

    now = utcnow_naive()
    cutoff = now + timedelta(minutes=threshold_minutes)
    accounts = list(db.scalars(select(KuaishouOAuthAccount)).all())
    refreshed = 0
    failed = 0
    for acc in accounts:
        if acc.status == "expired":
            continue
        if acc.refresh_token_expires_at is not None and acc.refresh_token_expires_at <= now:
            acc.status = "expired"
            acc.last_error = "refresh_token 已过期，请重新使用 auth_code 授权"
            db.commit()
            handle_account_expired(
                db,
                account_kind="kuaishou_oauth",
                account_id=acc.id,
                label=acc.account_name,
                error_msg=acc.last_error,
                brand_id=acc.brand_id,
            )
            failed += 1
            continue
        if acc.access_token_expires_at is None or acc.access_token_expires_at <= cutoff:
            try:
                refresh_oauth_account(db, acc, http_client=http_client)
                refreshed += 1
            except Exception:
                failed += 1
    return {"checked": len(accounts), "refreshed": refreshed, "failed": failed}


def get_valid_access_token_for_brand(
    db: Session,
    *,
    brand_id: int | None = None,
    advertiser_id: str | None = None,
    auto_refresh: bool = True,
    http_client: httpx.Client | None = None,
) -> tuple[str, str | None]:
    accounts = list(
        db.scalars(
            select(KuaishouOAuthAccount).order_by(KuaishouOAuthAccount.id.asc())
        ).all()
    )
    selected: KuaishouOAuthAccount | None = None

    if advertiser_id:
        target_adv = str(advertiser_id).strip()
        for acc in accounts:
            if acc.status == "expired":
                continue
            advs = [str(x) for x in (acc.advertiser_ids or [])]
            if target_adv in advs or acc.primary_advertiser_id == target_adv:
                selected = acc
                break

    if selected is None and brand_id is not None:
        for acc in accounts:
            if acc.status != "expired" and acc.brand_id == brand_id:
                selected = acc
                break

    if selected is None:
        for acc in accounts:
            if acc.status != "expired":
                selected = acc
                break

    if selected is not None:
        now = utcnow_naive()
        if (
            auto_refresh
            and selected.access_token_expires_at is not None
            and selected.access_token_expires_at <= now + timedelta(minutes=10)
        ):
            try:
                selected = refresh_oauth_account(db, selected, http_client=http_client)
            except Exception:
                pass
        tok = decrypt_str(selected.encrypted_access_token)
        adv = advertiser_id or selected.primary_advertiser_id or (
            str(selected.advertiser_ids[0]) if selected.advertiser_ids else None
        )
        return tok, adv

    return get_valid_access_token(db, auto_refresh=auto_refresh, http_client=http_client)


def exchange_auth_code(
    db: Session,
    *,
    auth_code: str,
    app_id: int | str | None = None,
    secret: str | None = None,
    advertiser_id: int | str | None = None,
    updated_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    resolved_app_id, resolved_secret = _get_global_app_creds(db, app_id=app_id, secret=secret)
    req_body = {
        "app_id": resolved_app_id,
        "secret": resolved_secret,
        "auth_code": auth_code.strip(),
    }

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(KUAISHOU_TOKEN_URL, json=req_body)
        resp.raise_for_status()
        body = resp.json()
    finally:
        if own_client:
            client.close()

    if body.get("code") != 0:
        raise ValueError(
            f"Kuaishou OAuth exchange failed (code={body.get('code')}): {body.get('message', 'unknown error')}"
        )

    _, existing_meta = get_decrypted_credential(db, "kuaishou_open")
    access_token, refresh_token, adv_str, token_exp, refresh_exp = _extract_oauth_result(
        body, fallback_advertiser_id=advertiser_id or existing_meta.get("advertiser_id")
    )

    new_payload: dict[str, Any] = {
        "app_id": resolved_app_id,
        "secret": resolved_secret,
        "access_token": access_token,
    }
    if refresh_token:
        new_payload["refresh_token"] = refresh_token
    if adv_str:
        new_payload["advertiser_id"] = adv_str

    new_meta = {
        "app_id": resolved_app_id,
        "advertiser_id": adv_str,
        "token_expires_at": token_exp.isoformat() if token_exp else None,
        "refresh_expires_at": refresh_exp.isoformat() if refresh_exp else None,
        "last_verified_at": utcnow_naive().isoformat(),
    }
    record = save_encrypted_credential(
        db,
        provider="kuaishou_open",
        payload=new_payload,
        meta=new_meta,
        updated_by=updated_by,
        merge_existing=True,
    )
    return {
        "success": True,
        "advertiser_id": adv_str,
        "token_expires_at": token_exp,
        "refresh_expires_at": refresh_exp,
        "meta": dict(record.meta or {}),
        "message": "快手 OAuth Token 换取并加密保存成功",
    }


def refresh_access_token(
    db: Session,
    *,
    app_id: int | str | None = None,
    secret: str | None = None,
    refresh_token: str | None = None,
    updated_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    existing_payload, existing_meta = get_decrypted_credential(db, "kuaishou_open")
    resolved_app_id, resolved_secret = _get_global_app_creds(db, app_id=app_id, secret=secret)
    resolved_refresh = refresh_token or existing_payload.get("refresh_token")

    if not resolved_refresh:
        raise ValueError("Kuaishou refresh_token is not configured.")

    req_body = {
        "app_id": resolved_app_id,
        "secret": resolved_secret,
        "refresh_token": str(resolved_refresh),
    }

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(KUAISHOU_REFRESH_URL, json=req_body)
        resp.raise_for_status()
        body = resp.json()
    finally:
        if own_client:
            client.close()

    if body.get("code") != 0:
        raise ValueError(
            f"Kuaishou OAuth refresh failed (code={body.get('code')}): {body.get('message', 'unknown error')}"
        )

    access_token, new_refresh, adv_str, token_exp, refresh_exp = _extract_oauth_result(
        body, fallback_advertiser_id=existing_meta.get("advertiser_id") or existing_payload.get("advertiser_id")
    )

    new_payload: dict[str, Any] = {
        "app_id": resolved_app_id,
        "secret": resolved_secret,
        "access_token": access_token,
        "refresh_token": new_refresh or resolved_refresh,
    }
    if adv_str:
        new_payload["advertiser_id"] = adv_str

    new_meta = {
        "app_id": resolved_app_id,
        "advertiser_id": adv_str,
        "token_expires_at": token_exp.isoformat() if token_exp else None,
        "refresh_expires_at": refresh_exp.isoformat() if refresh_exp else existing_meta.get("refresh_expires_at"),
        "last_verified_at": utcnow_naive().isoformat(),
    }
    record = save_encrypted_credential(
        db,
        provider="kuaishou_open",
        payload=new_payload,
        meta=new_meta,
        updated_by=updated_by,
        merge_existing=True,
    )
    return {
        "success": True,
        "advertiser_id": adv_str,
        "token_expires_at": token_exp,
        "refresh_expires_at": _parse_iso_dt(new_meta.get("refresh_expires_at")),
        "meta": dict(record.meta or {}),
        "message": "快手 access_token 刷新成功",
    }


def get_valid_access_token(
    db: Session,
    *,
    auto_refresh: bool = True,
    http_client: httpx.Client | None = None,
) -> tuple[str, str | None]:
    """Return (access_token, advertiser_id), auto-refreshing if near expiry."""
    payload, meta = get_decrypted_credential(db, "kuaishou_open")
    access_token = payload.get("access_token")
    advertiser_id = payload.get("advertiser_id") or meta.get("advertiser_id")
    adv_str = str(advertiser_id) if advertiser_id is not None else None

    if not access_token:
        raise ValueError("Kuaishou OpenAPI access_token is not configured.")

    expires_at = _parse_iso_dt(meta.get("token_expires_at"))
    now = utcnow_naive()
    if (
        auto_refresh
        and expires_at is not None
        and expires_at <= now + timedelta(minutes=5)
        and payload.get("refresh_token")
        and (payload.get("app_id") or meta.get("app_id"))
        and (payload.get("secret") or payload.get("app_secret"))
    ):
        refresh_access_token(db, http_client=http_client)
        payload, meta = get_decrypted_credential(db, "kuaishou_open")
        access_token = payload.get("access_token")
        advertiser_id = payload.get("advertiser_id") or meta.get("advertiser_id")
        adv_str = str(advertiser_id) if advertiser_id is not None else None

    return str(access_token), adv_str
