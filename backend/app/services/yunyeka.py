from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.database import get_active
from app.models.system import CredentialPoolItem
from app.services.credential_pool import (
    decrypt_pool_item_payload,
    get_active_pool_items,
    mark_pool_item_status,
)
from app.services.kuaishou_oauth import get_decrypted_credential

YUNYEKA_BASE_URL = "https://9879852.top"
YUNYEKA_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=45.0, write=15.0, pool=15.0)
YUNYEKA_TIMEOUT_FRIENDLY_MSG = (
    "嗨创下单响应超时（上游排队较慢，请先核对嗨创后台是否已生成订单后再决定是否重试）"
)


class YunyekaError(RuntimeError):
    pass


def format_yunyeka_error(exc: Exception) -> str:
    msg = str(exc).strip()
    if (
        isinstance(exc, httpx.TimeoutException)
        or "timed out" in msg.lower()
        or "timeout" in msg.lower()
    ):
        return YUNYEKA_TIMEOUT_FRIENDLY_MSG
    return msg or "嗨创接口调用失败"


def parse_yunyeka_balance(raw: Any) -> Decimal:
    if raw is None or raw == "":
        return Decimal("0")
    cleaned = str(raw).replace(",", "").strip()
    return Decimal(cleaned)


def _extract_pair(payload: dict[str, Any]) -> tuple[str, str] | None:
    token_id = (
        payload.get("tokenId")
        or payload.get("token_id")
        or payload.get("TokenId")
        or payload.get("TokenID")
    )
    token_key = (
        payload.get("tokenKey")
        or payload.get("token_key")
        or payload.get("TokenKey")
    )
    if token_id and token_key:
        return str(token_id).strip(), str(token_key).strip()
    return None


def _get_yunyeka_candidates(
    db: Session, *, preferred_item_id: int | None = None
) -> list[tuple[CredentialPoolItem | None, str, str]]:
    candidates: list[tuple[CredentialPoolItem | None, str, str]] = []
    if preferred_item_id is not None:
        preferred = get_active(db, CredentialPoolItem, preferred_item_id)
        if preferred is not None and preferred.provider == "yunyeka":
            pair = _extract_pair(decrypt_pool_item_payload(preferred))
            if pair:
                candidates.append((preferred, pair[0], pair[1]))

    for item in get_active_pool_items(db, "yunyeka"):
        if preferred_item_id is not None and item.id == preferred_item_id:
            continue
        pair = _extract_pair(decrypt_pool_item_payload(item))
        if pair:
            candidates.append((item, pair[0], pair[1]))

    if not candidates:
        payload, _ = get_decrypted_credential(db, "yunyeka")
        pair = _extract_pair(payload)
        if pair:
            candidates.append((None, pair[0], pair[1]))

    return candidates


def _get_yunyeka_creds(db: Session, *, preferred_item_id: int | None = None) -> tuple[str, str]:
    candidates = _get_yunyeka_candidates(db, preferred_item_id=preferred_item_id)
    if not candidates:
        raise YunyekaError("嗨创 TokenID / TokenKey 尚未配置")
    return candidates[0][1], candidates[0][2]


def _post_form_with_creds(
    token_id: str,
    token_key: str,
    path: str,
    extra_fields: dict[str, Any] | None = None,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    form_data: dict[str, Any] = {
        "tokenId": token_id,
        "tokenKey": token_key,
    }
    if extra_fields:
        for k, v in extra_fields.items():
            if v is not None:
                form_data[k] = v

    url = f"{YUNYEKA_BASE_URL}{path}"
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=YUNYEKA_HTTP_TIMEOUT)
    try:
        resp = client.post(
            url,
            data=form_data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        body = resp.json()
    except httpx.TimeoutException as exc:
        raise YunyekaError(YUNYEKA_TIMEOUT_FRIENDLY_MSG) from exc
    finally:
        if own_client:
            client.close()

    if not isinstance(body, dict):
        raise YunyekaError(f"嗨创返回非 JSON 对象: {body}")
    if int(body.get("status", 0) or 0) != 1:
        raise YunyekaError(str(body.get("message") or "嗨创接口返回失败"))
    return body


def _post_form(
    db: Session,
    path: str,
    extra_fields: dict[str, Any] | None = None,
    *,
    preferred_item_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    token_id, token_key = _get_yunyeka_creds(db, preferred_item_id=preferred_item_id)
    return _post_form_with_creds(
        token_id, token_key, path, extra_fields, http_client=http_client
    )


def _is_balance_or_auth_error(msg: str) -> tuple[bool, str]:
    lowered = msg.lower()
    if any(k in msg for k in ("余额不足", "余额不够", "资金不足")) or "balance" in lowered:
        return True, "exhausted"
    if any(k in msg for k in ("密钥", "签名", "无效", "不存在", "停用")) or any(
        k in lowered for k in ("token", "auth", "invalid")
    ):
        return True, "error"
    return False, "error"


def get_user_info(
    db: Session,
    *,
    preferred_item_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    candidates = _get_yunyeka_candidates(db, preferred_item_id=preferred_item_id)
    if not candidates:
        raise YunyekaError("嗨创 TokenID / TokenKey 尚未配置")

    if preferred_item_id is not None or len(candidates) == 1:
        item, tid, tkey = candidates[0]
        body = _post_form_with_creds(tid, tkey, "/api/user/getInfo", http_client=http_client)
        data = body.get("data") or {}
        bal = str(parse_yunyeka_balance(data.get("userBalance")))
        if item is not None:
            mark_pool_item_status(
                db,
                item,
                status="active" if Decimal(bal) > Decimal("0") else "exhausted",
                error=None if Decimal(bal) > Decimal("0") else "账户余额为 0",
                meta_updates={"balance": bal, "userName": data.get("userName")},
            )
        return {
            "id": data.get("id"),
            "userName": data.get("userName"),
            "userBalance": bal,
            "raw": data,
        }

    # Aggregate active pool balances when multiple accounts exist
    total_balance = Decimal("0")
    first_info: dict[str, Any] | None = None
    last_err: Exception | None = None
    for item, tid, tkey in candidates:
        try:
            body = _post_form_with_creds(tid, tkey, "/api/user/getInfo", http_client=http_client)
            data = body.get("data") or {}
            bal_dec = parse_yunyeka_balance(data.get("userBalance"))
            total_balance += bal_dec
            if item is not None:
                mark_pool_item_status(
                    db,
                    item,
                    status="active" if bal_dec > Decimal("0") else "exhausted",
                    error=None if bal_dec > Decimal("0") else "账户余额为 0",
                    meta_updates={"balance": str(bal_dec), "userName": data.get("userName")},
                )
            if first_info is None:
                first_info = {
                    "id": data.get("id"),
                    "userName": data.get("userName"),
                    "raw": data,
                }
        except Exception as exc:
            last_err = exc
            if item is not None:
                mark_pool_item_status(db, item, status="error", error=str(exc))

    if first_info is None:
        if last_err:
            raise last_err
        raise YunyekaError("嗨创账户余额查询失败")

    return {
        "id": first_info["id"],
        "userName": first_info["userName"],
        "userBalance": str(total_balance),
        "raw": first_info["raw"],
    }


def list_goods(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 50,
    goods_name: str | None = None,
    goods_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "page": page,
        "pageSize": min(max(1, page_size), 100),
    }
    if goods_name:
        fields["goodsName"] = goods_name
    if goods_id is not None:
        fields["goodsId"] = goods_id
    body = _post_form(db, "/api/goods/", fields, http_client=http_client)
    return body.get("data") or {}


def get_goods_detail(
    db: Session,
    goods_id: int,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    body = _post_form(
        db,
        "/api/goods/detail",
        {"goodsId": int(goods_id)},
        http_client=http_client,
    )
    data = body.get("data")
    if not isinstance(data, dict):
        raise YunyekaError(f"未获取到商品 {goods_id} 详情")
    return data


def snapshot_yunyeka_candidates(
    db: Session, *, preferred_item_id: int | None = None
) -> list[tuple[int | None, str, str, str, str | None]]:
    """Extract plain credential tuples on the main thread for thread-safe worker dispatch."""
    candidates = _get_yunyeka_candidates(db, preferred_item_id=preferred_item_id)
    out: list[tuple[int | None, str, str, str, str | None]] = []
    for pool_item, tid, tkey in candidates:
        if pool_item is not None:
            cached_bal_raw = (pool_item.meta or {}).get("balance")
            out.append(
                (
                    pool_item.id,
                    tid,
                    tkey,
                    pool_item.status or "active",
                    str(cached_bal_raw) if cached_bal_raw is not None else None,
                )
            )
        else:
            out.append((None, tid, tkey, "active", None))
    return out


def create_order_with_credentials(
    candidates_snapshot: list[tuple[int | None, str, str, str, str | None]],
    *,
    order_num: int,
    goods_type: int,
    goods_id: int,
    goods_model: dict[str, Any],
    customer_sn: str | None = None,
    qq: str | None = None,
    estimated_cost: Decimal | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Thread-safe, DB-free Yunyeka order submission with credential failover."""
    status_updates: list[tuple[int, str, str | None]] = []
    if not candidates_snapshot:
        return {
            "ok": False,
            "error": "嗨创 TokenID / TokenKey 尚未配置",
            "status_updates": status_updates,
        }

    fields: dict[str, Any] = {
        "orderNum": int(order_num),
        "goodsType": int(goods_type),
        "goodsId": int(goods_id),
        "goodsModel": json.dumps(goods_model, ensure_ascii=False),
    }
    if customer_sn:
        fields["customerSn"] = customer_sn
    if qq:
        fields["qq"] = qq

    last_err: str | None = None
    for idx, (pool_item_id, tid, tkey, item_status, cached_bal_raw) in enumerate(
        candidates_snapshot
    ):
        if pool_item_id is not None:
            if item_status == "exhausted" and idx + 1 < len(candidates_snapshot):
                continue
            if estimated_cost is not None and cached_bal_raw is not None:
                try:
                    cached_bal = parse_yunyeka_balance(cached_bal_raw)
                    if cached_bal < estimated_cost and idx + 1 < len(candidates_snapshot):
                        status_updates.append(
                            (
                                pool_item_id,
                                "exhausted",
                                f"当前余额 {cached_bal} 不足本单预估费用 {estimated_cost}",
                            )
                        )
                        continue
                except Exception:
                    pass

        try:
            body = _post_form_with_creds(
                tid, tkey, "/api/order/", fields, http_client=http_client
            )
            data = body.get("data")
            yunyeka_order_id = body.get("id")
            if yunyeka_order_id is None and isinstance(data, dict):
                yunyeka_order_id = data.get("id") or data.get("orderId")
            if yunyeka_order_id is None:
                raise YunyekaError("嗨创下单成功但未返回订单 ID")

            if pool_item_id is not None and item_status != "active":
                status_updates.append((pool_item_id, "active", None))

            return {
                "ok": True,
                "res": {
                    "yunyeka_order_id": str(yunyeka_order_id),
                    "message": body.get("message", "下单成功"),
                    "raw": body,
                },
                "used_cred_id": pool_item_id,
                "status_updates": status_updates,
            }
        except Exception as exc:
            last_err = format_yunyeka_error(exc)
            should_failover, next_status = _is_balance_or_auth_error(last_err)
            if pool_item_id is not None:
                status_updates.append((pool_item_id, next_status, last_err))
            if should_failover and idx + 1 < len(candidates_snapshot):
                continue
            return {
                "ok": False,
                "error": last_err,
                "status_updates": status_updates,
            }

    return {
        "ok": False,
        "error": last_err or "嗨创所有可用账号下单均失败",
        "status_updates": status_updates,
    }


def create_order_with_failover(
    db: Session,
    *,
    order_num: int,
    goods_type: int,
    goods_id: int,
    goods_model: dict[str, Any],
    customer_sn: str | None = None,
    qq: str | None = None,
    estimated_cost: Decimal | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[dict[str, Any], int | None]:
    candidates = _get_yunyeka_candidates(db)
    if not candidates:
        raise YunyekaError("嗨创 TokenID / TokenKey 尚未配置")

    fields: dict[str, Any] = {
        "orderNum": int(order_num),
        "goodsType": int(goods_type),
        "goodsId": int(goods_id),
        "goodsModel": json.dumps(goods_model, ensure_ascii=False),
    }
    if customer_sn:
        fields["customerSn"] = customer_sn
    if qq:
        fields["qq"] = qq

    last_err: Exception | None = None
    for idx, (pool_item, tid, tkey) in enumerate(candidates):
        if pool_item is not None:
            if pool_item.status == "exhausted" and idx + 1 < len(candidates):
                continue
            cached_bal_raw = (pool_item.meta or {}).get("balance")
            if estimated_cost is not None and cached_bal_raw is not None:
                try:
                    cached_bal = parse_yunyeka_balance(cached_bal_raw)
                    if cached_bal < estimated_cost and idx + 1 < len(candidates):
                        mark_pool_item_status(
                            db,
                            pool_item,
                            status="exhausted",
                            error=f"当前余额 {cached_bal} 不足本单预估费用 {estimated_cost}",
                        )
                        continue
                except Exception:
                    pass

        try:
            body = _post_form_with_creds(
                tid, tkey, "/api/order/", fields, http_client=http_client
            )
            data = body.get("data")
            yunyeka_order_id = body.get("id")
            if yunyeka_order_id is None and isinstance(data, dict):
                yunyeka_order_id = data.get("id") or data.get("orderId")
            if yunyeka_order_id is None:
                raise YunyekaError("嗨创下单成功但未返回订单 ID")

            if pool_item is not None and pool_item.status != "active":
                mark_pool_item_status(db, pool_item, status="active", error=None)

            return (
                {
                    "yunyeka_order_id": str(yunyeka_order_id),
                    "message": body.get("message", "下单成功"),
                    "raw": body,
                },
                pool_item.id if pool_item is not None else None,
            )
        except Exception as exc:
            err_msg = format_yunyeka_error(exc)
            last_err = YunyekaError(err_msg) if err_msg != str(exc) else exc
            should_failover, next_status = _is_balance_or_auth_error(err_msg)
            if pool_item is not None:
                mark_pool_item_status(db, pool_item, status=next_status, error=err_msg)
            if should_failover and idx + 1 < len(candidates):
                continue
            if last_err is not exc:
                raise last_err from exc
            raise

    if last_err is not None:
        raise last_err
    raise YunyekaError("嗨创所有可用账号下单均失败")


def create_order(
    db: Session,
    *,
    order_num: int,
    goods_type: int,
    goods_id: int,
    goods_model: dict[str, Any],
    customer_sn: str | None = None,
    qq: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    res, _ = create_order_with_failover(
        db,
        order_num=order_num,
        goods_type=goods_type,
        goods_id=goods_id,
        goods_model=goods_model,
        customer_sn=customer_sn,
        qq=qq,
        http_client=http_client,
    )
    return res


def query_orders(
    db: Session,
    order_ids: list[str] | str,
    *,
    query_type: str = "1",
    preferred_item_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    if isinstance(order_ids, list):
        clean_ids = [str(oid).strip() for oid in order_ids if str(oid).strip()]
        if not clean_ids:
            return []
        joined = ",".join(clean_ids)
    else:
        joined = str(order_ids).strip()
        if not joined:
            return []

    body = _post_form(
        db,
        "/api/order/query",
        {"orderId": joined, "type": str(query_type)},
        preferred_item_id=preferred_item_id,
        http_client=http_client,
    )
    data = body.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        return [data]
    return []
