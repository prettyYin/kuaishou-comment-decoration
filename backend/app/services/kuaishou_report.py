from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_str
from app.models.base import utcnow_naive
from app.models.system import KuaishouOAuthAccount, SystemConfig
from app.services.kuaishou_oauth import refresh_oauth_account

logger = logging.getLogger(__name__)

ESP_MATERIAL_REPORT_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/report/materialReport"
)
ESP_STOREWIDE_REPORT_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/report/storewideReport"
)

SYS_KEY_REPORT_AMOUNT_DIVISOR = "kuaishou_esp_report_amount_divisor"

METRIC_DATE_MODES = (
    "today",
    "yesterday",
    "recent_3d",
    "recent_7d",
    "recent_30d",
    "follow_rule_date",
)
METRIC_SORT_MODES = ("cost_desc", "gmv_desc", "roi_desc", "create_time_desc")
METRIC_KEYS = (
    "cost_total",
    "gmv",
    "roi",
    "order_count",
    "impressions",
    "clicks",
    "ctr",
    "cvr",
    "cpm",
    "play_3s_rate",
    "play_5s_rate",
    "play_end_rate",
)

STANDARD_SELECT_COLUMNS_FULL = [
    "costTotal",
    "gmv",
    "roi",
    "t0Gmv",
    "t0Roi",
    "t0OrderCnt",
    "paiedOrder",
    "adShow",
    "impression",
    "photoClick",
    "actionbarClick",
    "click",
    "espClickRatio",
    "adShow1kCost",
    "playedThreeSeconds",
    "playedFiveSeconds",
    "playedEnd",
    "play3sRatio",
    "play5sRatio",
    "playEndRatio",
]
STANDARD_SELECT_COLUMNS_FALLBACK = [
    "costTotal",
    "gmv",
    "roi",
    "adShow",
    "impression",
    "photoClick",
    "actionbarClick",
    "click",
]
STOREWIDE_PRODUCT_SELECT_COLUMNS = [
    "costTotal",
    "t0GMV",
    "t0Roi",
    "t0OrderCnt",
    "t0OrderCntCost",
    "itemEntranceClkCnt",
    "showCnt",
    "playedThreeSeconds",
    "playedFiveSeconds",
    "playedEnd",
    "play3sRatio",
    "play5sRatio",
    "playEndRatio",
]
STOREWIDE_LIVE_SELECT_COLUMNS = [
    "costTotal",
    "t0GMV",
    "t0Roi",
    "t0OrderCnt",
    "t0OrderCntCost",
    "showCnt",
    "livePlayCnt",
    "playedThreeSeconds",
    "playedFiveSeconds",
    "playedEnd",
    "play3sRatio",
    "play5sRatio",
    "playEndRatio",
]

REPORT_CACHE_TTL_SEC = 120.0
_TZ_CN = timezone(timedelta(hours=8))


class _ReportIntervalLimiter:
    """Thread-safe interval & cooldown limiter for Jinniu report OpenAPI."""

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

    def trigger_cooldown(self, seconds: float = 4.0) -> None:
        with self._lock:
            target = time.monotonic() + max(0.0, float(seconds))
            if target > self._next_allowed:
                self._next_allowed = target


_REPORT_LIMITER = _ReportIntervalLimiter(0.55)
_CACHE_LOCK = threading.Lock()
_REPORT_CACHE: dict[tuple[int, str, str], tuple[float, dict[str, Any]]] = {}


def clear_report_cache() -> None:
    with _CACHE_LOCK:
        _REPORT_CACHE.clear()


def _coerce_adv_id(adv_id: str) -> int | str:
    return int(adv_id) if adv_id.isdigit() else adv_id


def _to_float(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    try:
        f = float(val)
        return f if f == f else 0.0
    except Exception:
        return 0.0


def _to_int(val: Any) -> int:
    if val is None or val == "":
        return 0
    try:
        return int(round(float(val)))
    except Exception:
        return 0


def _pick_first_nonzero(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    first_present: Any = None
    for k in keys:
        if k in row and row[k] is not None and row[k] != "":
            if first_present is None:
                first_present = row[k]
            if _to_float(row[k]) > 0:
                return row[k]
    return first_present


def _load_amount_divisor(db: Session) -> float:
    row = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_REPORT_AMOUNT_DIVISOR)
    )
    if row is not None and row.value is not None:
        try:
            d = float(row.value)
            if d > 0:
                return d
        except Exception:
            pass
    # Jinniu ESP report APIs (materialReport / storewideReport) return cost_total and gmv in li (1/1000 yuan)
    return 1000.0


def resolve_metric_date_range(
    metric_date_mode: str | None,
    *,
    rule_date_mode: str = "recent_days",
    rule_recent_days: int = 7,
    rule_fixed_start_date: str | None = None,
    rule_fixed_end_date: str | None = None,
    now_utc8: datetime | None = None,
) -> tuple[int, int, str, str]:
    now = now_utc8 or datetime.now(_TZ_CN)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_TZ_CN)
    else:
        now = now.astimezone(_TZ_CN)

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    mode = (metric_date_mode or "recent_7d").strip()

    if mode == "today":
        sd = today_start
        ed = now
    elif mode == "yesterday":
        sd = today_start - timedelta(days=1)
        ed = today_start - timedelta(milliseconds=1)
    elif mode == "recent_3d":
        sd = today_start - timedelta(days=2)
        ed = now
    elif mode == "recent_30d":
        sd = today_start - timedelta(days=29)
        ed = now
    elif mode == "follow_rule_date":
        if (
            rule_date_mode == "fixed_range"
            and rule_fixed_start_date
            and rule_fixed_end_date
        ):
            try:
                sd = datetime.strptime(rule_fixed_start_date.strip(), "%Y-%m-%d").replace(
                    hour=0, minute=0, second=0, microsecond=0, tzinfo=_TZ_CN
                )
                ed = datetime.strptime(rule_fixed_end_date.strip(), "%Y-%m-%d").replace(
                    hour=23, minute=59, second=59, microsecond=999000, tzinfo=_TZ_CN
                )
            except ValueError:
                sd = today_start - timedelta(days=max(0, int(rule_recent_days or 7) - 1))
                ed = now
        else:
            days = max(1, int(rule_recent_days or 7))
            sd = today_start - timedelta(days=days - 1)
            ed = now
    else:  # recent_7d default
        sd = today_start - timedelta(days=6)
        ed = now

    return (
        int(sd.timestamp() * 1000),
        int(ed.timestamp() * 1000),
        sd.strftime("%Y-%m-%d"),
        ed.strftime("%Y-%m-%d"),
    )


def _is_rate_limit_response(code: Any, message: Any) -> bool:
    if str(code or "").strip() == "400001":
        return True
    msg = str(message or "").lower()
    return any(kw in msg for kw in ("限流", "频繁", "too many", "rate limit"))


def _is_transient_server_error(code: Any, message: Any) -> bool:
    if str(code or "").strip() in ("500", "502", "503", "504", "500000"):
        return True
    msg = str(message or "").lower()
    return any(
        kw in msg
        for kw in ("系统错误", "系统繁忙", "服务异常", "内部错误", "超时", "timeout")
    )


def _is_auth_error(code: Any, message: Any) -> bool:
    try:
        if code is not None and int(code) in (
            401,
            401000,
            401001,
            401002,
            401003,
            402004,
            400002,
        ):
            return True
    except Exception:
        pass
    msg = str(message or "").lower()
    return any(
        kw in msg
        for kw in ("access token错误", "token", "过期", "失效", "未授权", "auth", "expire")
    )


def _is_storewide_unavailable_error(code: Any, message: Any) -> bool:
    if _is_auth_error(code, message) or _is_rate_limit_response(code, message):
        return False
    msg = str(message or "").lower()
    return any(
        kw in msg
        for kw in (
            "未开通",
            "不支持全站",
            "无全站",
            "全站权限",
            "暂无全站",
            "场景不支持",
            "未开启全站",
            "not open",
            "storewide",
        )
    )


def _is_column_param_error(code: Any, message: Any) -> bool:
    if _is_auth_error(code, message) or _is_rate_limit_response(code, message):
        return False
    msg = str(message or "").lower()
    return any(
        kw in msg
        for kw in ("select_column", "列", "指标", "字段", "column", "不合法", "不支持该指标")
    )


class _ReportApiError(ValueError):
    def __init__(self, message: str, *, code: Any = None, raw_message: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.raw_message = raw_message


def _post_esp_report(
    client: httpx.Client,
    url: str,
    access_token: str,
    payload: dict[str, Any],
    *,
    skip_sleep: bool,
) -> dict[str, Any]:
    headers = {
        "Access-Token": access_token,
        "Content-Type": "application/json",
    }
    last_err = "请求失败"
    for attempt in range(3):
        _REPORT_LIMITER.acquire(skip=skip_sleep)
        try:
            resp = client.post(url, headers=headers, json=payload)
        except Exception as exc:
            last_err = str(exc)
            if attempt < 2 and not skip_sleep:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise _ReportApiError(f"网络异常：{last_err}") from exc

        if resp.status_code in (429, 500, 502, 503, 504):
            last_err = f"HTTP {resp.status_code}"
            _REPORT_LIMITER.trigger_cooldown(3.0)
            if attempt < 2 and not skip_sleep:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise _ReportApiError(f"报表接口限流或服务暂不可用 ({last_err})")

        if resp.status_code in (401, 403):
            raise _ReportApiError(
                f"快手授权失效或无报表权限 (HTTP {resp.status_code})",
                code=resp.status_code,
            )

        if resp.status_code >= 400:
            raise _ReportApiError(f"报表接口请求失败 (HTTP {resp.status_code})")

        body = resp.json()
        code = body.get("code")
        msg = body.get("message")
        if code == 0:
            return body

        if _is_rate_limit_response(code, msg) or _is_transient_server_error(code, msg):
            last_err = f"code={code}: {msg}"
            _REPORT_LIMITER.trigger_cooldown(2.0)
            if attempt < 2:
                if not skip_sleep:
                    time.sleep(1.0 * (attempt + 1))
                continue
            raise _ReportApiError(f"报表接口临时异常 ({last_err})", code=code, raw_message=msg)

        raise _ReportApiError(
            f"报表接口返回错误 (code={code}): {msg or '未知错误'}",
            code=code,
            raw_message=msg,
        )

    raise _ReportApiError(last_err)


def _extract_report_rows(body: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    data = body.get("data")
    if not isinstance(data, dict):
        return [], 0
    rows: list[dict[str, Any]] = []
    for k in ("detail", "details", "list", "items"):
        val = data.get(k)
        if isinstance(val, list):
            rows = [x for x in val if isinstance(x, dict)]
            break
    total = _to_int(data.get("total_count") or data.get("totalCount") or len(rows))
    return rows, total


def _fetch_standard_material_report_for_adv(
    client: httpx.Client,
    access_token: str,
    adv_id: str,
    start_ms: int,
    end_ms: int,
    *,
    skip_sleep: bool,
) -> list[dict[str, Any]]:
    select_cols = list(STANDARD_SELECT_COLUMNS_FULL)
    all_rows: list[dict[str, Any]] = []
    page = 1
    page_size = 500
    while page <= 20:
        payload = {
            "advertiser_id": _coerce_adv_id(adv_id),
            "report_scene_type": 20011,
            "view_type": 5,
            "time_condition": {
                "begin_time": start_ms,
                "end_time": end_ms,
                "group_type": 3,
            },
            "page_info": {"current_page": page, "page_size": page_size},
            "select_column": select_cols,
        }
        try:
            body = _post_esp_report(
                client,
                ESP_MATERIAL_REPORT_URL,
                access_token,
                payload,
                skip_sleep=skip_sleep,
            )
        except _ReportApiError as exc:
            if (
                page == 1
                and select_cols is not STANDARD_SELECT_COLUMNS_FALLBACK
                and _is_column_param_error(exc.code, exc.raw_message)
            ):
                select_cols = list(STANDARD_SELECT_COLUMNS_FALLBACK)
                payload["select_column"] = select_cols
                body = _post_esp_report(
                    client,
                    ESP_MATERIAL_REPORT_URL,
                    access_token,
                    payload,
                    skip_sleep=skip_sleep,
                )
            else:
                raise

        rows, total = _extract_report_rows(body)
        all_rows.extend(rows)
        if len(rows) < page_size or page * page_size >= total:
            break
        page += 1
    return all_rows


def _fetch_storewide_material_report_for_adv(
    client: httpx.Client,
    access_token: str,
    adv_id: str,
    start_ms: int,
    end_ms: int,
    *,
    query_version: int,
    view_type: int,
    select_columns: list[str],
    skip_sleep: bool,
) -> list[dict[str, Any]]:
    all_rows: list[dict[str, Any]] = []
    page = 1
    page_size = 1000
    while page <= 20:
        payload = {
            "advertiser_id": _coerce_adv_id(adv_id),
            "start_time": start_ms,
            "end_time": end_ms,
            "group_type": 3,
            "query_version": query_version,
            "view_type": view_type,
            "select_columns": select_columns,
            "sort_condition": [{"name": "costTotal", "sort_type": 2}],
            "page_info": {"current_page": page, "page_size": page_size},
        }
        body = _post_esp_report(
            client,
            ESP_STOREWIDE_REPORT_URL,
            access_token,
            payload,
            skip_sleep=skip_sleep,
        )
        rows, total = _extract_report_rows(body)
        all_rows.extend(rows)
        if len(rows) < page_size or page * page_size >= total:
            break
        last = rows[-1]
        if _to_float(last.get("cost_total")) <= 0 and _to_float(last.get("t0_gmv")) <= 0:
            break
        page += 1
    return all_rows


def empty_photo_metrics(
    metric_date_mode: str = "recent_7d",
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    return {
        "cost_total": 0.0,
        "gmv": 0.0,
        "roi": 0.0,
        "order_count": 0,
        "impressions": 0,
        "clicks": 0,
        "ctr": 0.0,
        "cvr": 0.0,
        "cpm": 0.0,
        "play_3s_rate": 0.0,
        "play_5s_rate": 0.0,
        "play_end_rate": 0.0,
        "metric_date_mode": metric_date_mode,
        "start_date": start_date,
        "end_date": end_date,
        "sources": [],
    }


def _normalize_ratio_fraction(raw: Any) -> float:
    val = _to_float(raw)
    if val <= 0.0:
        return 0.0
    if val > 1.0:
        val = val / 100.0
    return min(1.0, val)


def _resolve_play_count(
    row: dict[str, Any],
    count_keys: tuple[str, ...],
    ratio_keys: tuple[str, ...],
    row_impressions: int,
) -> float:
    cnt = _to_float(_pick_first_nonzero(row, count_keys))
    if cnt > 0.0:
        return cnt
    ratio = _normalize_ratio_fraction(_pick_first_nonzero(row, ratio_keys))
    if ratio > 0.0 and row_impressions > 0:
        return float(row_impressions) * ratio
    return 0.0


def _accumulate_row(
    buckets: dict[str, dict[str, Any]],
    row: dict[str, Any],
    *,
    source_tag: str,
    divisor: float,
    advertiser_id: str | None = None,
) -> None:
    pid = str(row.get("photo_id_str") or row.get("photo_id") or "").strip()
    if not pid:
        return
    bucket = buckets.setdefault(
        pid,
        {
            "cost_total": 0.0,
            "gmv": 0.0,
            "order_count": 0,
            "impressions": 0,
            "clicks": 0,
            "played_3s": 0.0,
            "played_5s": 0.0,
            "played_end": 0.0,
            "sources": set(),
            "photo_name": None,
            "cover_url": None,
            "advertiser_id": advertiser_id,
        },
    )
    if not bucket["photo_name"] and row.get("photo_name"):
        bucket["photo_name"] = str(row.get("photo_name")).strip() or None
    if not bucket["cover_url"] and row.get("cover_url"):
        bucket["cover_url"] = str(row.get("cover_url")).strip() or None
    if not bucket["advertiser_id"] and advertiser_id:
        bucket["advertiser_id"] = advertiser_id
    cost_raw = _pick_first_nonzero(row, ("cost_total", "charge", "cost"))
    bucket["cost_total"] += _to_float(cost_raw) / divisor

    gmv_raw = _pick_first_nonzero(row, ("t0_gmv", "gmv", "t0_order_payment_amt"))
    bucket["gmv"] += _to_float(gmv_raw) / divisor

    ord_raw = _pick_first_nonzero(row, ("t0_order_cnt", "paied_order", "order_count"))
    bucket["order_count"] += _to_int(ord_raw)

    imp_raw = _pick_first_nonzero(row, ("show_cnt", "ad_show", "impression"))
    row_imp = _to_int(imp_raw)
    bucket["impressions"] += row_imp

    clk_raw = _pick_first_nonzero(
        row, ("actionbar_click", "item_entrance_clk_cnt", "ad_item_click", "photo_click", "click")
    )
    bucket["clicks"] += _to_int(clk_raw)

    bucket["played_3s"] += _resolve_play_count(
        row,
        ("played_three_seconds", "playedThreeSeconds"),
        ("play3s_ratio", "play3sRatio"),
        row_imp,
    )
    bucket["played_5s"] += _resolve_play_count(
        row,
        ("played_five_seconds", "playedFiveSeconds"),
        ("play5s_ratio", "play5sRatio"),
        row_imp,
    )
    bucket["played_end"] += _resolve_play_count(
        row,
        ("played_end", "playedEnd"),
        ("play_end_ratio", "playEndRatio"),
        row_imp,
    )
    bucket["sources"].add(source_tag)


def fetch_account_photo_metrics(
    db: Session,
    oauth_account_id: int,
    *,
    metric_date_mode: str = "recent_7d",
    rule_date_mode: str = "recent_days",
    rule_recent_days: int = 7,
    rule_fixed_start_date: str | None = None,
    rule_fixed_end_date: str | None = None,
    brand_id: int | None = None,
    http_client: httpx.Client | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    start_ms, end_ms, start_date_str, end_date_str = resolve_metric_date_range(
        metric_date_mode,
        rule_date_mode=rule_date_mode,
        rule_recent_days=rule_recent_days,
        rule_fixed_start_date=rule_fixed_start_date,
        rule_fixed_end_date=rule_fixed_end_date,
    )

    cache_key = (int(oauth_account_id), start_date_str, end_date_str)
    if use_cache and http_client is None:
        with _CACHE_LOCK:
            cached = _REPORT_CACHE.get(cache_key)
            if cached is not None:
                ts, payload = cached
                if time.monotonic() - ts < REPORT_CACHE_TTL_SEC:
                    return payload

    acc = db.scalar(
        select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == oauth_account_id)
    )
    if acc is None:
        return {
            "metrics_by_photo_id": {},
            "start_date": start_date_str,
            "end_date": end_date_str,
            "metric_date_mode": metric_date_mode,
            "advertiser_count": 0,
            "warnings": [],
            "errors": [f"授权账户#{oauth_account_id}不存在"],
        }
    if acc.status == "expired":
        return {
            "metrics_by_photo_id": {},
            "start_date": start_date_str,
            "end_date": end_date_str,
            "metric_date_mode": metric_date_mode,
            "advertiser_count": 0,
            "warnings": [],
            "errors": [f"授权账户「{acc.account_name}」令牌已过期，请先续期或重新授权"],
        }
    if brand_id is not None and acc.brand_id is not None and acc.brand_id != brand_id:
        return {
            "metrics_by_photo_id": {},
            "start_date": start_date_str,
            "end_date": end_date_str,
            "metric_date_mode": metric_date_mode,
            "advertiser_count": 0,
            "warnings": [],
            "errors": [f"授权账户「{acc.account_name}」不属于当前品牌"],
        }

    now = utcnow_naive()
    if (
        acc.access_token_expires_at is not None
        and acc.access_token_expires_at <= now + timedelta(minutes=10)
        and http_client is None
    ):
        try:
            acc = refresh_oauth_account(db, acc)
        except Exception:
            pass

    access_token = decrypt_str(acc.encrypted_access_token)
    if not access_token:
        return {
            "metrics_by_photo_id": {},
            "start_date": start_date_str,
            "end_date": end_date_str,
            "metric_date_mode": metric_date_mode,
            "advertiser_count": 0,
            "warnings": [],
            "errors": [f"授权账户「{acc.account_name}」缺少有效访问令牌"],
        }

    adv_ids: list[str] = []
    if acc.primary_advertiser_id:
        s_primary = str(acc.primary_advertiser_id).strip()
        if s_primary:
            adv_ids.append(s_primary)
    for raw_adv in acc.advertiser_ids or []:
        s_adv = str(raw_adv).strip()
        if s_adv and s_adv not in adv_ids:
            adv_ids.append(s_adv)

    if not adv_ids:
        return {
            "metrics_by_photo_id": {},
            "start_date": start_date_str,
            "end_date": end_date_str,
            "metric_date_mode": metric_date_mode,
            "advertiser_count": 0,
            "warnings": [],
            "errors": [f"授权账户「{acc.account_name}」暂无可用广告主 ID"],
        }

    divisor = _load_amount_divisor(db)
    buckets: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    errors: list[str] = []

    skip_sleep = http_client is not None
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        auth_failed = False
        for adv_id in adv_ids:
            try:
                std_rows = _fetch_standard_material_report_for_adv(
                    client,
                    access_token,
                    adv_id,
                    start_ms,
                    end_ms,
                    skip_sleep=skip_sleep,
                )
                for row in std_rows:
                    _accumulate_row(
                        buckets, row, source_tag="standard", divisor=divisor, advertiser_id=adv_id
                    )
            except _ReportApiError as exc:
                if _is_auth_error(exc.code, exc.raw_message):
                    errors.append(f"快手授权令牌无效或已过期（{exc}），请重新授权或同步最新 Token")
                    auth_failed = True
                    break
                errors.append(f"广告主 {adv_id} 标准推广报表异常：{exc}")
                continue
            except Exception as exc:
                errors.append(f"广告主 {adv_id} 标准推广报表异常：{exc}")
                continue

            for qv, vt, cols, tag in (
                (4, 164, STOREWIDE_PRODUCT_SELECT_COLUMNS, "storewide_product"),
                (5, 162, STOREWIDE_LIVE_SELECT_COLUMNS, "storewide_live"),
            ):
                try:
                    sw_rows = _fetch_storewide_material_report_for_adv(
                        client,
                        access_token,
                        adv_id,
                        start_ms,
                        end_ms,
                        query_version=qv,
                        view_type=vt,
                        select_columns=cols,
                        skip_sleep=skip_sleep,
                    )
                    for row in sw_rows:
                        _accumulate_row(
                            buckets, row, source_tag=tag, divisor=divisor, advertiser_id=adv_id
                        )
                except _ReportApiError as exc:
                    if _is_auth_error(exc.code, exc.raw_message):
                        errors.append(f"快手授权令牌无效或已过期（{exc}），请重新授权或同步最新 Token")
                        auth_failed = True
                        break
                    if _is_storewide_unavailable_error(exc.code, exc.raw_message):
                        warnings.append(f"广告主 {adv_id} 未开通或暂不支持全站推广报表，已保留标准推广数据")
                    else:
                        errors.append(f"广告主 {adv_id} 全站推广报表异常：{exc}")
                except Exception as exc:
                    errors.append(f"广告主 {adv_id} 全站推广报表异常：{exc}")
            if auth_failed:
                break
    finally:
        if own_client:
            client.close()

    finalized: dict[str, dict[str, Any]] = {}
    for pid, b in buckets.items():
        cost = round(float(b["cost_total"]), 2)
        gmv = round(float(b["gmv"]), 2)
        orders = int(b["order_count"])
        impressions = int(b["impressions"])
        clicks = int(b["clicks"])
        roi = round(gmv / cost, 4) if cost > 0 else 0.0
        ctr = round((clicks / impressions) * 100.0, 2) if impressions > 0 else 0.0
        cvr = round((orders / clicks) * 100.0, 2) if clicks > 0 else 0.0
        cpm = round((cost / impressions) * 1000.0, 2) if impressions > 0 else 0.0
        play_3s_rate = (
            round(min(100.0, (float(b.get("played_3s") or 0.0) / impressions) * 100.0), 2)
            if impressions > 0
            else 0.0
        )
        play_5s_rate = (
            round(min(100.0, (float(b.get("played_5s") or 0.0) / impressions) * 100.0), 2)
            if impressions > 0
            else 0.0
        )
        play_end_rate = (
            round(min(100.0, (float(b.get("played_end") or 0.0) / impressions) * 100.0), 2)
            if impressions > 0
            else 0.0
        )
        finalized[pid] = {
            "cost_total": cost,
            "gmv": gmv,
            "roi": roi,
            "order_count": orders,
            "impressions": impressions,
            "clicks": clicks,
            "ctr": ctr,
            "cvr": cvr,
            "cpm": cpm,
            "play_3s_rate": play_3s_rate,
            "play_5s_rate": play_5s_rate,
            "play_end_rate": play_end_rate,
            "metric_date_mode": metric_date_mode,
            "start_date": start_date_str,
            "end_date": end_date_str,
            "sources": sorted(b["sources"]),
            "photo_name": b.get("photo_name"),
            "cover_url": b.get("cover_url"),
            "advertiser_id": b.get("advertiser_id"),
        }

    # Deduplicate warnings while preserving order
    dedup_warnings = list(dict.fromkeys(warnings))
    result = {
        "metrics_by_photo_id": finalized,
        "start_date": start_date_str,
        "end_date": end_date_str,
        "metric_date_mode": metric_date_mode,
        "advertiser_count": len(adv_ids),
        "warnings": dedup_warnings,
        "errors": errors,
    }
    if use_cache and not errors and http_client is None:
        with _CACHE_LOCK:
            _REPORT_CACHE[cache_key] = (time.monotonic(), result)
    return result


def normalize_metric_filters(raw: Any) -> dict[str, dict[str, float]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for key in METRIC_KEYS:
        node = raw.get(key)
        if not isinstance(node, dict):
            continue
        cleaned: dict[str, float] = {}
        for bound in ("min", "max"):
            v = node.get(bound)
            if v is not None and v != "":
                try:
                    fv = float(v)
                    if fv >= 0:
                        cleaned[bound] = fv
                except Exception:
                    pass
        if cleaned:
            out[key] = cleaned
    return out


def has_active_metric_filters(raw: Any) -> bool:
    return bool(normalize_metric_filters(raw))


def match_metric_filters(metrics: dict[str, Any] | None, raw_filters: Any) -> bool:
    filters = normalize_metric_filters(raw_filters)
    if not filters:
        return True
    m = metrics or {}
    for key, bounds in filters.items():
        val = _to_float(m.get(key))
        min_v = bounds.get("min")
        max_v = bounds.get("max")
        if min_v is not None and val < min_v:
            return False
        if max_v is not None and val > max_v:
            return False
    return True


def sort_candidates_by_metric(
    items: list[dict[str, Any]],
    sort_by: str | None = "cost_desc",
) -> list[dict[str, Any]]:
    mode = (sort_by or "cost_desc").strip()
    copied = list(items)

    def _ct(it: dict[str, Any]) -> float:
        return _to_float(it.get("create_time"))

    def _m(it: dict[str, Any], k: str) -> float:
        metrics = it.get("metrics")
        if isinstance(metrics, dict):
            return _to_float(metrics.get(k))
        return 0.0

    if mode == "gmv_desc":
        copied.sort(key=lambda it: (-_m(it, "gmv"), -_m(it, "cost_total"), -_ct(it)))
    elif mode == "roi_desc":
        copied.sort(key=lambda it: (-_m(it, "roi"), -_m(it, "cost_total"), -_ct(it)))
    elif mode == "create_time_desc":
        copied.sort(key=lambda it: (-_ct(it), -_m(it, "cost_total")))
    else:  # cost_desc
        copied.sort(key=lambda it: (-_m(it, "cost_total"), -_ct(it)))
    return copied
