from __future__ import annotations

import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.database as database_module
from app.models.base import utcnow_naive
from app.models.packaging import (
    AutoPackagingQueueItem,
    AutoPackagingRule,
    AutoPackagingRun,
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.system import SystemConfig
from app.services import yunyeka as yunyeka_svc
from app.services.feishu import send_group_text_notification
from app.services.kuaishou_rename import (
    _parse_date_range_ms,
    browse_esp_video_library,
    fetch_photo_metadata,
)
from app.services.kuaishou_report import (
    empty_photo_metrics,
    fetch_account_photo_metrics,
    has_active_metric_filters,
    match_metric_filters,
    resolve_metric_date_range,
    sort_candidates_by_metric,
)
from app.services.notifications import create_in_app_notification
from app.services.packaging import (
    batch_lookup_materials,
    create_packaging_order,
    run_async_tag_material_by_id,
)

logger = logging.getLogger(__name__)

_AUTO_PKG_LOCK = threading.Lock()
_QUEUE_WORKER_LOCK = threading.Lock()
SYS_KEY_QUEUE_BALANCE_ALERT_SENT = "auto_packaging_balance_alert_sent"
_TZ_CN = timezone(timedelta(hours=8))


def _match_keywords(
    photo_name: str | None,
    include_keywords: list[str] | None,
    exclude_keywords: list[str] | None,
) -> bool:
    name_lower = str(photo_name or "").strip().lower()
    clean_excludes = [str(w).strip().lower() for w in (exclude_keywords or []) if str(w).strip()]
    if clean_excludes and any(kw in name_lower for kw in clean_excludes):
        return False

    clean_includes = [str(w).strip().lower() for w in (include_keywords or []) if str(w).strip()]
    if not clean_includes:
        return True
    return any(kw in name_lower for kw in clean_includes)


def _resolve_rule_date_window(rule: AutoPackagingRule) -> tuple[str | None, str | None, int]:
    if rule.date_mode == "fixed_range" and rule.fixed_start_date and rule.fixed_end_date:
        return rule.fixed_start_date, rule.fixed_end_date, 30
    return None, None, max(1, min(30, int(rule.recent_days or 7)))


def _normalize_create_time_ms(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = int(float(raw))
    except Exception:
        return None
    if val <= 0:
        return None
    return val * 1000 if val < 10_000_000_000 else val


def _load_local_packaged_sets(
    db: Session, pids: list[str], *, rule_id: int | None = None
) -> tuple[dict[str, Material], set[str]]:
    if not pids:
        return {}, set()
    existing_mats: dict[str, Material] = {}
    active_order_pids: set[str] = set()
    # Chunk by 500 to stay safely within SQLite bind parameter limits
    for i in range(0, len(pids), 500):
        chunk = pids[i : i + 500]
        for m in db.scalars(select(Material).where(Material.photo_id.in_(chunk))).all():
            existing_mats[m.photo_id] = m
        active_order_pids.update(
            db.scalars(
                select(PackagingOrder.photo_id).where(
                    PackagingOrder.photo_id.in_(chunk),
                    PackagingOrder.status.notin_(("failed", "refunded")),
                )
            ).all()
        )
        if rule_id is not None:
            active_order_pids.update(
                db.scalars(
                    select(AutoPackagingQueueItem.photo_id).where(
                        AutoPackagingQueueItem.rule_id == rule_id,
                        AutoPackagingQueueItem.photo_id.in_(chunk),
                        AutoPackagingQueueItem.status.in_(
                            ("pending", "processing", "paused_balance")
                        ),
                    )
                ).all()
            )
    return existing_mats, active_order_pids


def _is_locally_packaged(
    pid: str,
    existing_mats: dict[str, Material],
    active_order_pids: set[str],
) -> bool:
    mat = existing_mats.get(pid)
    return pid in active_order_pids or (
        mat is not None and (mat.is_packaged or mat.rename_status == "success")
    )


def _is_locally_unavailable(pid: str, existing_mats: dict[str, Material]) -> bool:
    mat = existing_mats.get(pid)
    return bool(mat is not None and mat.visibility_status in ("deleted", "hidden"))


def _is_unavailable_photo_status(photo_status: Any) -> bool:
    if photo_status is None or photo_status == "":
        return False
    try:
        return int(photo_status) != 1
    except Exception:
        return False


_TRANSIENT_SHORT_URL_ERROR_KEYWORDS = (
    "限流",
    "额度",
    "鉴权",
    "网络",
    "超时",
    "连接失败",
    "代理",
    "timeout",
    "rate limit",
    "http 429",
    "http 5",
    "http 401",
    "http 402",
    "http 403",
    "尚未配置",
)
_PERMANENT_SHORT_URL_UNAVAILABLE_KEYWORDS = (
    "暂无法生成快手短链",
    "可能已删除",
    "仅自己可见",
    "未公开发布",
    "已屏蔽",
    "不可见",
    "作品不存在",
    "视频不存在",
)


def _is_permanent_short_url_unavailable_error(err_msg: str | None) -> bool:
    s = str(err_msg or "").strip()
    if not s:
        return False
    s_lower = s.lower()
    if any(kw in s_lower for kw in _TRANSIENT_SHORT_URL_ERROR_KEYWORDS):
        return False
    return any(kw in s_lower for kw in _PERMANENT_SHORT_URL_UNAVAILABLE_KEYWORDS)


def _estimate_modes_cost_per_material(
    db: Session, modes_config: list[dict[str, Any]]
) -> Decimal:
    total = Decimal("0.00")
    for mode in modes_config or []:
        gid = mode.get("yunyeka_goods_id")
        if gid is None:
            continue
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(YunyekaGoodsMapping.goods_id == int(gid))
        )
        if mapping is None:
            continue
        if mapping.requires_comments:
            allocs = mode.get("group_allocations") or []
            qty = sum(max(0, int(a.get("count") or 0)) for a in allocs if isinstance(a, dict))
            if qty <= 0:
                qty = int(mode.get("comment_count") or 0)
        else:
            qty = int(mode.get("order_num") or 0)
        if qty > 0:
            total += Decimal(mapping.goods_price) * Decimal(qty)
    return total.quantize(Decimal("0.01"))


def _estimate_single_mode_cost(db: Session, mode: dict[str, Any]) -> Decimal:
    return _estimate_modes_cost_per_material(db, [mode])


def _is_insufficient_balance_error(err_msg: str | None) -> bool:
    if not err_msg:
        return False
    is_special, kind = yunyeka_svc._is_balance_or_auth_error(str(err_msg))
    return bool(is_special and kind == "exhausted")


def _get_balance_alert_sent(db: Session) -> bool:
    row = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_QUEUE_BALANCE_ALERT_SENT)
    )
    if row is None or row.value is None:
        return False
    return str(row.value).strip().lower() in ("1", "true", "yes")


def _set_balance_alert_sent(db: Session, sent: bool) -> None:
    row = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_QUEUE_BALANCE_ALERT_SENT)
    )
    val = "1" if sent else "0"
    if row is None:
        db.add(SystemConfig(key=SYS_KEY_QUEUE_BALANCE_ALERT_SENT, value=val))
    else:
        row.value = val


def _today_start_naive(now_utc8: datetime | None = None) -> datetime:
    now_cn = now_utc8 or datetime.now(_TZ_CN)
    if now_cn.tzinfo is None:
        now_cn = now_cn.replace(tzinfo=_TZ_CN)
    else:
        now_cn = now_cn.astimezone(_TZ_CN)
    cn_midnight = now_cn.replace(hour=0, minute=0, second=0, microsecond=0)
    return cn_midnight.astimezone(timezone.utc).replace(tzinfo=None)


def get_rule_today_ordered_count(db: Session, rule_id: int) -> int:
    start_dt = _today_start_naive()
    cnt = db.scalar(
        select(func.count(func.distinct(PackagingOrder.material_id))).where(
            PackagingOrder.auto_rule_id == rule_id,
            PackagingOrder.status.notin_(("failed", "refunded")),
            PackagingOrder.created_at >= start_dt,
        )
    )
    return int(cnt or 0)


def get_rule_total_ordered_count(db: Session, rule_id: int) -> int:
    cnt = db.scalar(
        select(func.count(func.distinct(PackagingOrder.material_id))).where(
            PackagingOrder.auto_rule_id == rule_id,
            PackagingOrder.status.notin_(("failed", "refunded")),
        )
    )
    return int(cnt or 0)


def _collect_account_metrics(
    db: Session,
    rule: AutoPackagingRule,
    account_ids: list[int],
    *,
    metric_date_mode: str,
    metric_start_date: str,
    metric_end_date: str,
    strict_metrics: bool,
    http_client: httpx.Client | None,
) -> tuple[
    dict[tuple[int, str], dict[str, Any]],
    set[int],
    str,
    str,
    list[str],
    list[str],
]:
    metrics_by_acc_pid: dict[tuple[int, str], dict[str, Any]] = {}
    blocked_account_ids: set[int] = set()
    warnings: list[str] = []
    errors: list[str] = []

    for acc_id in account_ids:
        try:
            rep = fetch_account_photo_metrics(
                db,
                acc_id,
                metric_date_mode=metric_date_mode,
                rule_date_mode=rule.date_mode or "recent_days",
                rule_recent_days=int(rule.recent_days or 7),
                rule_fixed_start_date=rule.fixed_start_date,
                rule_fixed_end_date=rule.fixed_end_date,
                brand_id=rule.brand_id,
                http_client=http_client,
            )
        except Exception as exc:
            rep = {
                "metrics_by_photo_id": {},
                "start_date": metric_start_date,
                "end_date": metric_end_date,
                "warnings": [],
                "errors": [str(exc)],
            }
        metric_start_date = rep.get("start_date") or metric_start_date
        metric_end_date = rep.get("end_date") or metric_end_date
        for w in rep.get("warnings") or []:
            warnings.append(f"账户#{acc_id}: {w}")
        rep_errors = rep.get("errors") or []
        if rep_errors:
            joined = "; ".join(str(e) for e in rep_errors)
            if strict_metrics:
                blocked_account_ids.add(acc_id)
                errors.append(
                    f"账户#{acc_id} 报表拉取失败（已启用严格风控中止该账户本轮下单）：{joined}"
                )
            else:
                warnings.append(
                    f"账户#{acc_id} 报表拉取失败（未设指标筛选条件，已跳过指标过滤）：{joined}"
                )
        for pid, m_dict in (rep.get("metrics_by_photo_id") or {}).items():
            metrics_by_acc_pid[(acc_id, str(pid))] = m_dict

    return (
        metrics_by_acc_pid,
        blocked_account_ids,
        metric_start_date,
        metric_end_date,
        warnings,
        errors,
    )


def _scan_report_first_mode(
    db: Session,
    rule: AutoPackagingRule,
    account_ids: list[int],
    *,
    create_start_ms: int,
    create_end_ms: int,
    metric_date_mode: str,
    metric_filters: dict[str, Any],
    metric_sort_by: str,
    metric_start_date: str,
    metric_end_date: str,
    max_matches: int | None,
    http_client: httpx.Client | None,
) -> dict[str, Any]:
    """Mode A: Report-first candidate selection + on-demand metadata verification."""
    (
        metrics_by_acc_pid,
        blocked_account_ids,
        metric_start_date,
        metric_end_date,
        warnings,
        errors,
    ) = _collect_account_metrics(
        db,
        rule,
        account_ids,
        metric_date_mode=metric_date_mode,
        metric_start_date=metric_start_date,
        metric_end_date=metric_end_date,
        strict_metrics=True,
        http_client=http_client,
    )

    dedup_candidates: dict[str, dict[str, Any]] = {}
    for (acc_id, pid), m_dict in metrics_by_acc_pid.items():
        if acc_id in blocked_account_ids:
            continue
        if pid not in dedup_candidates:
            dedup_candidates[pid] = {
                "photo_id": pid,
                "photo_name": m_dict.get("photo_name"),
                "cover_url": m_dict.get("cover_url"),
                "advertiser_id": m_dict.get("advertiser_id"),
                "oauth_account_id": acc_id,
                "metrics": m_dict,
            }

    scanned_count = len(dedup_candidates)

    # 1. In-memory metric filter + keyword pre-filter (keep items lacking photo_name for metadata verify)
    pre_filtered: list[dict[str, Any]] = []
    for cand in dedup_candidates.values():
        if not match_metric_filters(cand["metrics"], metric_filters):
            continue
        pname = cand.get("photo_name")
        if pname and not _match_keywords(pname, rule.include_keywords, rule.exclude_keywords):
            continue
        pre_filtered.append(cand)

    # 2. Sort by metric priority before local DB + metadata verification so early-stop picks top items
    pre_filtered = sort_candidates_by_metric(pre_filtered, metric_sort_by)

    # 3. Exclude locally packaged / active order materials
    existing_mats, active_order_pids = _load_local_packaged_sets(
        db, [c["photo_id"] for c in pre_filtered], rule_id=rule.id
    )
    skipped_packaged = 0
    to_verify: list[dict[str, Any]] = []
    for cand in pre_filtered:
        if _is_locally_packaged(cand["photo_id"], existing_mats, active_order_pids):
            skipped_packaged += 1
            continue
        if _is_locally_unavailable(cand["photo_id"], existing_mats):
            continue
        to_verify.append(cand)

    # 4. Batch metadata lookup (10 per request, 90d window only) to verify photo_tag & create_time
    matched_items: list[dict[str, Any]] = []
    by_acc_chunks: dict[int, list[dict[str, Any]]] = {}
    for cand in to_verify:
        by_acc_chunks.setdefault(int(cand["oauth_account_id"]), []).append(cand)

    # Interleave or iterate by priority order in batches of 10
    for i in range(0, len(to_verify), 10):
        if max_matches is not None and len(matched_items) >= max_matches:
            break
        batch = to_verify[i : i + 10]
        # Group this priority slice by oauth_account_id
        slice_by_acc: dict[int, list[dict[str, Any]]] = {}
        for cand in batch:
            slice_by_acc.setdefault(int(cand["oauth_account_id"]), []).append(cand)

        meta_map: dict[str, dict[str, Any]] = {}
        for acc_id, sub_cands in slice_by_acc.items():
            sub_pids = [c["photo_id"] for c in sub_cands]
            try:
                found = fetch_photo_metadata(
                    db,
                    sub_pids,
                    brand_id=rule.brand_id,
                    oauth_account_id=acc_id,
                    skip_older_fallback=True,
                    http_client=http_client,
                )
                meta_map.update(found)
            except Exception as exc:
                warnings.append(f"账户#{acc_id} 批量反查素材详情异常：{exc}")

            # Fallback for sub-advertiser photos whose primary_advertiser_id didn't return metadata
            missing_by_adv: dict[str, list[str]] = {}
            for c in sub_cands:
                pid = c["photo_id"]
                adv_id = str(c.get("advertiser_id") or "").strip()
                if pid not in meta_map and adv_id:
                    missing_by_adv.setdefault(adv_id, []).append(pid)
            for adv_id, m_pids in missing_by_adv.items():
                try:
                    found_adv = fetch_photo_metadata(
                        db,
                        m_pids,
                        brand_id=rule.brand_id,
                        advertiser_id=adv_id,
                        skip_older_fallback=True,
                        http_client=http_client,
                    )
                    meta_map.update(found_adv)
                except Exception:
                    pass

        for cand in batch:
            pid = cand["photo_id"]
            meta = meta_map.get(pid)
            if not meta:
                continue

            tags = [str(t).strip() for t in (meta.get("photo_tag") or []) if t is not None]
            if "已包装" in tags:
                skipped_packaged += 1
                continue
            if _is_unavailable_photo_status(meta.get("photo_status")):
                continue

            ct_ms = _normalize_create_time_ms(meta.get("create_time"))
            if ct_ms is None or ct_ms < create_start_ms or ct_ms > create_end_ms:
                continue

            final_name = meta.get("photo_name") or cand.get("photo_name")
            if not _match_keywords(final_name, rule.include_keywords, rule.exclude_keywords):
                continue

            merged = {
                **cand,
                "photo_name": final_name,
                "photo_tag": tags,
                "cover_url": meta.get("cover_url") or cand.get("cover_url"),
                "advertiser_id": meta.get("advertiser_id") or cand.get("advertiser_id"),
                "create_time": meta.get("create_time"),
                "already_in_ledger": pid in existing_mats,
            }
            matched_items.append(merged)
            if max_matches is not None and len(matched_items) >= max_matches:
                break

    matched_items = sort_candidates_by_metric(matched_items, metric_sort_by)
    return {
        "scanned_count": scanned_count,
        "skipped_packaged_count": skipped_packaged,
        "matched_items": matched_items,
        "warnings": warnings,
        "errors": errors,
        "metric_start_date": metric_start_date,
        "metric_end_date": metric_end_date,
    }


def scan_rule_candidates(
    db: Session,
    rule: AutoPackagingRule,
    *,
    http_client: httpx.Client | None = None,
    max_matches: int | None = None,
) -> dict[str, Any]:
    start_date, end_date, days = _resolve_rule_date_window(rule)
    account_ids = [int(aid) for aid in (rule.oauth_account_ids or []) if aid is not None]
    metric_date_mode = getattr(rule, "metric_date_mode", None) or "recent_7d"
    metric_filters = getattr(rule, "metric_filters", None) or {}
    metric_sort_by = getattr(rule, "metric_sort_by", None) or "cost_desc"
    strict_metrics = has_active_metric_filters(metric_filters)
    _, _, metric_start_date, metric_end_date = resolve_metric_date_range(
        metric_date_mode,
        rule_date_mode=rule.date_mode or "recent_days",
        rule_recent_days=int(rule.recent_days or 7),
        rule_fixed_start_date=rule.fixed_start_date,
        rule_fixed_end_date=rule.fixed_end_date,
    )
    create_start_ms, create_end_ms = _parse_date_range_ms(start_date, end_date, days)

    # Mode A: Report-first routing when active metric filters exclude zero-metric materials
    zero_metrics = empty_photo_metrics(metric_date_mode, metric_start_date, metric_end_date)
    if strict_metrics and not match_metric_filters(zero_metrics, metric_filters):
        mode_a = _scan_report_first_mode(
            db,
            rule,
            account_ids,
            create_start_ms=create_start_ms,
            create_end_ms=create_end_ms,
            metric_date_mode=metric_date_mode,
            metric_filters=metric_filters,
            metric_sort_by=metric_sort_by,
            metric_start_date=metric_start_date,
            metric_end_date=metric_end_date,
            max_matches=max_matches,
            http_client=http_client,
        )
        matched_items = mode_a["matched_items"]
        cost_per_mat = _estimate_modes_cost_per_material(db, rule.modes_config)
        total_est = (cost_per_mat * Decimal(len(matched_items))).quantize(Decimal("0.01"))
        return {
            "scanned_count": mode_a["scanned_count"],
            "skipped_packaged_count": mode_a["skipped_packaged_count"],
            "matched_items": matched_items,
            "estimated_cost_per_material": cost_per_mat,
            "total_estimated_cost": total_est,
            "metric_date_mode": metric_date_mode,
            "metric_start_date": mode_a["metric_start_date"],
            "metric_end_date": mode_a["metric_end_date"],
            "warnings": list(dict.fromkeys(mode_a["warnings"])),
            "errors": mode_a["errors"],
        }

    # Mode B: Video-library scan with server-side query_value pushdown & full pagination (<= 8000)
    clean_includes = [str(w).strip() for w in (rule.include_keywords or []) if str(w).strip()]
    query_terms: list[str | None] = clean_includes if clean_includes else [None]
    can_stream_early_stop = (
        max_matches is not None
        and not strict_metrics
        and metric_sort_by == "create_time_desc"
        and len(query_terms) == 1
    )

    raw_by_pid: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    warnings: list[str] = []
    stream_eligible_count = 0

    for acc_id in account_ids:
        for q_term in query_terms:
            page_num = 1
            while page_num <= 160:
                try:
                    res = browse_esp_video_library(
                        db,
                        oauth_account_id=acc_id,
                        brand_id=rule.brand_id,
                        query_value=q_term,
                        start_date=start_date,
                        end_date=end_date,
                        days=days,
                        page_num=page_num,
                        page_size=50,
                        http_client=http_client,
                    )
                except Exception as exc:
                    errors.append(f"账户#{acc_id}: {exc}")
                    break

                page_items = res.get("items") or []
                new_pids_in_page: list[str] = []
                for item in page_items:
                    pid = str(item.get("photo_id") or "").strip()
                    if pid and pid not in raw_by_pid:
                        copied = dict(item)
                        copied["oauth_account_id"] = acc_id
                        raw_by_pid[pid] = copied
                        new_pids_in_page.append(pid)

                if can_stream_early_stop and new_pids_in_page:
                    ex_m, act_p = _load_local_packaged_sets(db, new_pids_in_page)
                    for pid in new_pids_in_page:
                        it = raw_by_pid[pid]
                        tags = [str(t).strip() for t in (it.get("photo_tag") or []) if t is not None]
                        if (
                            "已包装" in tags
                            or _is_locally_packaged(pid, ex_m, act_p)
                            or _is_unavailable_photo_status(it.get("photo_status"))
                            or it.get("visibility_status") in ("deleted", "hidden")
                            or _is_locally_unavailable(pid, ex_m)
                        ):
                            continue
                        if _match_keywords(
                            it.get("photo_name"), rule.include_keywords, rule.exclude_keywords
                        ):
                            stream_eligible_count += 1
                    if stream_eligible_count >= int(max_matches or 0):
                        break

                total = int(res.get("total") or 0)
                if len(page_items) < 50 or page_num * 50 >= total:
                    break
                page_num += 1
            if can_stream_early_stop and stream_eligible_count >= int(max_matches or 0):
                break
        if can_stream_early_stop and stream_eligible_count >= int(max_matches or 0):
            break

    # Fetch Jinniu material metrics (standard + storewide across all advertisers)
    (
        metrics_by_acc_pid,
        blocked_account_ids,
        metric_start_date,
        metric_end_date,
        rep_warnings,
        rep_errors,
    ) = _collect_account_metrics(
        db,
        rule,
        account_ids,
        metric_date_mode=metric_date_mode,
        metric_start_date=metric_start_date,
        metric_end_date=metric_end_date,
        strict_metrics=strict_metrics,
        http_client=http_client,
    )
    warnings.extend(rep_warnings)
    errors.extend(rep_errors)

    all_pids = list(raw_by_pid.keys())
    existing_mats, active_order_pids = _load_local_packaged_sets(
        db, all_pids, rule_id=rule.id
    )

    skipped_packaged = 0
    matched_items: list[dict[str, Any]] = []
    for pid, item in raw_by_pid.items():
        tags = [str(t).strip() for t in (item.get("photo_tag") or []) if t is not None]
        is_already_packaged = "已包装" in tags or _is_locally_packaged(
            pid, existing_mats, active_order_pids
        )
        if is_already_packaged:
            skipped_packaged += 1
            continue
        if (
            _is_unavailable_photo_status(item.get("photo_status"))
            or item.get("visibility_status") in ("deleted", "hidden")
            or _is_locally_unavailable(pid, existing_mats)
        ):
            continue

        acc_id_item = item.get("oauth_account_id")
        if acc_id_item in blocked_account_ids:
            continue

        if not _match_keywords(
            item.get("photo_name"), rule.include_keywords, rule.exclude_keywords
        ):
            continue

        metrics = (
            metrics_by_acc_pid.get((int(acc_id_item), pid))
            if acc_id_item is not None
            else None
        ) or empty_photo_metrics(metric_date_mode, metric_start_date, metric_end_date)
        item["metrics"] = metrics

        if strict_metrics and not match_metric_filters(metrics, metric_filters):
            continue

        matched_items.append(item)

    matched_items = sort_candidates_by_metric(matched_items, metric_sort_by)

    cost_per_mat = _estimate_modes_cost_per_material(db, rule.modes_config)
    total_est = (cost_per_mat * Decimal(len(matched_items))).quantize(Decimal("0.01"))

    return {
        "scanned_count": len(all_pids),
        "skipped_packaged_count": skipped_packaged,
        "matched_items": matched_items,
        "estimated_cost_per_material": cost_per_mat,
        "total_estimated_cost": total_est,
        "metric_date_mode": metric_date_mode,
        "metric_start_date": metric_start_date,
        "metric_end_date": metric_end_date,
        "warnings": list(dict.fromkeys(warnings)),
        "errors": errors,
    }


def _fetch_yunyeka_balance(
    db: Session, *, http_client: httpx.Client | None = None
) -> Decimal | None:
    try:
        info = yunyeka_svc.get_user_info(db, http_client=http_client)
        raw_bal = info.get("userBalance")
        if raw_bal is not None:
            return Decimal(str(raw_bal)).quantize(Decimal("0.01"))
    except Exception:
        pass
    return None


def _parse_gid_list(raw_val: Any) -> list[int]:
    out: list[int] = []
    if raw_val is None:
        return out
    items: list[Any] = []
    if isinstance(raw_val, list):
        items = raw_val
    elif isinstance(raw_val, str) and raw_val.strip():
        s = raw_val.strip()
        try:
            parsed = json.loads(s)
            items = parsed if isinstance(parsed, list) else [s]
        except Exception:
            items = [x.strip() for x in s.split(",") if x.strip()]
    else:
        items = [raw_val]
    for it in items:
        try:
            gid = int(it)
            if gid > 0 and gid not in out:
                out.append(gid)
        except Exception:
            pass
    return out


def _get_rule_feishu_group_ids(rule: AutoPackagingRule) -> list[int]:
    ids = _parse_gid_list(getattr(rule, "feishu_group_ids_json", None))
    if rule.feishu_group_id and rule.feishu_group_id not in ids:
        ids.insert(0, int(rule.feishu_group_id))
    return ids


def _load_global_balance_alert_config(db: Session) -> tuple[bool, Decimal, list[int]]:
    keys = (
        "yunyeka_balance_alert_enabled",
        "yunyeka_balance_alert_threshold",
        "yunyeka_balance_alert_feishu_group_id",
        "yunyeka_balance_alert_feishu_group_ids",
    )
    rows = {
        c.key: c.value
        for c in db.scalars(select(SystemConfig).where(SystemConfig.key.in_(keys))).all()
    }
    raw_enabled = rows.get("yunyeka_balance_alert_enabled")
    if isinstance(raw_enabled, bool):
        enabled = raw_enabled
    elif isinstance(raw_enabled, str):
        enabled = raw_enabled.strip().lower() not in ("false", "0", "no", "off", "")
    elif raw_enabled is None:
        enabled = True
    else:
        enabled = bool(raw_enabled)

    raw_threshold = rows.get("yunyeka_balance_alert_threshold")
    threshold = Decimal("0")
    if raw_threshold is not None and str(raw_threshold).strip() != "":
        try:
            threshold = max(Decimal("0"), Decimal(str(raw_threshold)))
        except Exception:
            threshold = Decimal("0")

    gids = _parse_gid_list(rows.get("yunyeka_balance_alert_feishu_group_ids"))
    for legacy_gid in _parse_gid_list(rows.get("yunyeka_balance_alert_feishu_group_id")):
        if legacy_gid not in gids:
            gids.append(legacy_gid)
    return enabled, threshold, gids


def dry_run_auto_rule(
    db: Session,
    rule: AutoPackagingRule,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    scan = scan_rule_candidates(db, rule, http_client=http_client)
    balance = _fetch_yunyeka_balance(db, http_client=http_client)
    matched = scan["matched_items"]
    now = utcnow_naive()

    run_entry = AutoPackagingRun(
        rule_id=rule.id,
        trigger_type="dry_run",
        status="success" if not scan["errors"] else "partial",
        scanned_count=scan["scanned_count"],
        matched_count=len(matched),
        skipped_packaged_count=scan["skipped_packaged_count"],
        ordered_material_count=0,
        created_order_count=0,
        failed_order_count=0,
        estimated_cost=scan["total_estimated_cost"],
        balance_snapshot=balance,
        details=[
            {
                "photo_id": m["photo_id"],
                "photo_name": m.get("photo_name"),
                "action": "dry_run_matched",
                "metrics": m.get("metrics"),
            }
            for m in matched[:100]
        ],
        error_message="; ".join(scan["errors"])[:1000] if scan["errors"] else None,
        started_at=now,
        finished_at=now,
    )
    db.add(run_entry)
    db.commit()

    return {
        "rule_id": rule.id,
        "scanned_count": scan["scanned_count"],
        "skipped_packaged_count": scan["skipped_packaged_count"],
        "matched_count": len(matched),
        "estimated_cost_per_material": scan["estimated_cost_per_material"],
        "total_estimated_cost": scan["total_estimated_cost"],
        "current_balance": balance,
        "metric_date_mode": scan.get("metric_date_mode") or "recent_7d",
        "metric_start_date": scan.get("metric_start_date"),
        "metric_end_date": scan.get("metric_end_date"),
        "items": [
            {
                "photo_id": m["photo_id"],
                "photo_name": m.get("photo_name"),
                "advertiser_id": m.get("advertiser_id"),
                "oauth_account_id": m.get("oauth_account_id"),
                "create_time": m.get("create_time"),
                "cover_url": m.get("cover_url"),
                "already_in_ledger": bool(m.get("already_in_ledger")),
                "metrics": m.get("metrics"),
            }
            for m in matched
        ],
        "warnings": scan.get("warnings") or [],
        "errors": scan["errors"],
    }


def notify_global_yunyeka_balance_low(
    db: Session,
    *,
    balance: Decimal | None,
    required_amount: Decimal,
    paused_count: int = 0,
    source: str = "auto",
    global_enabled: bool | None = None,
    global_threshold: Decimal | None = None,
    global_feishu_gids: list[int] | None = None,
    http_client: httpx.Client | None = None,
) -> bool:
    """Send unified global Feishu balance alert once until balance recovers."""
    if _get_balance_alert_sent(db):
        return False

    if global_enabled is None or global_threshold is None or global_feishu_gids is None:
        global_enabled, global_threshold, global_feishu_gids = _load_global_balance_alert_config(
            db
        )

    _set_balance_alert_sent(db, True)
    db.commit()

    if not (global_enabled and global_feishu_gids):
        return False

    bal_text = f"¥{balance}" if balance is not None else "未知"
    lines = [f"**当前嗨创余额**：{bal_text}"]
    if global_threshold > Decimal("0"):
        lines.append(f"**所需金额 / 全局保护阈值**：¥{required_amount} / ¥{global_threshold}")
    else:
        lines.append(f"**本笔所需金额**：¥{required_amount}")
    if paused_count > 0:
        lines.append(f"**暂停排队订单数**：{paused_count} 笔")
    if source == "manual":
        lines.append("**处理说明**：当前包装下单因嗨创余额不足失败，请及时充值后重试。")
    else:
        lines.append("**处理说明**：已暂停自动化排队下单，待充值余额恢复后将自动续单。")

    for gid in global_feishu_gids:
        send_group_text_notification(
            db,
            gid,
            title="嗨创余额不足告警",
            lines=lines,
            event_type="balance_low",
            template="red",
            http_client=http_client,
        )
    return True


def _pause_queue_for_balance(
    db: Session,
    *,
    current_item: AutoPackagingQueueItem | None,
    rule: AutoPackagingRule | None,
    run_entry: AutoPackagingRun | None,
    balance: Decimal | None,
    required_amount: Decimal,
    global_enabled: bool,
    global_threshold: Decimal,
    global_feishu_gids: list[int],
    reason_msg: str,
    http_client: httpx.Client | None = None,
) -> int:
    now = utcnow_naive()
    paused_rule_ids: set[int] = set()
    paused_run_ids: set[int] = set()

    if current_item is not None:
        current_item.status = "paused_balance"
        current_item.error_message = reason_msg
        paused_rule_ids.add(current_item.rule_id)
        if current_item.run_id is not None:
            paused_run_ids.add(current_item.run_id)

    remaining_pending = list(
        db.scalars(
            select(AutoPackagingQueueItem).where(
                AutoPackagingQueueItem.status == "pending"
            )
        ).all()
    )
    for pending_item in remaining_pending:
        pending_item.status = "paused_balance"
        pending_item.error_message = reason_msg
        paused_rule_ids.add(pending_item.rule_id)
        if pending_item.run_id is not None:
            paused_run_ids.add(pending_item.run_id)

    paused_count = (1 if current_item is not None else 0) + len(remaining_pending)

    if rule is not None:
        paused_rule_ids.add(rule.id)
    for rid in paused_rule_ids:
        r_obj = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rid))
        if r_obj is not None:
            r_obj.last_run_status = "paused_balance"
            r_obj.last_error = reason_msg

    if run_entry is not None:
        paused_run_ids.add(run_entry.id)
    for run_id in paused_run_ids:
        run_obj = db.scalar(select(AutoPackagingRun).where(AutoPackagingRun.id == run_id))
        if run_obj is not None:
            run_obj.status = "paused_balance"
            run_obj.error_message = reason_msg
            run_obj.finished_at = now

    already_alerted = _get_balance_alert_sent(db)
    db.commit()

    if not already_alerted:
        rule_label = rule.name if rule is not None else "自动化包装队列"
        create_in_app_notification(
            db,
            category="balance_low",
            level="warning",
            title=f"嗨创余额不足，已暂停排队订单 · {rule_label}",
            content=reason_msg,
            brand_id=rule.brand_id if rule is not None else None,
            user_id=rule.created_by if rule is not None else None,
            rule_id=rule.id if rule is not None else None,
            target_path="/materials?tab=automation",
            meta={
                "balance": str(balance) if balance is not None else None,
                "required": str(required_amount),
                "threshold": str(global_threshold),
                "paused_count": paused_count,
            },
        )
        notify_global_yunyeka_balance_low(
            db,
            balance=balance,
            required_amount=required_amount,
            paused_count=paused_count,
            source="auto",
            global_enabled=global_enabled,
            global_threshold=global_threshold,
            global_feishu_gids=global_feishu_gids,
            http_client=http_client,
        )
    return paused_count


def build_run_details_from_queue_items(
    q_items: list[AutoPackagingQueueItem],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    by_pid: dict[str, dict[str, Any]] = {}
    succeeded_orders = 0
    failed_orders = 0
    pending_count = 0
    paused_count = 0
    ordered_pids: set[str] = set()

    for qi in q_items:
        entry = by_pid.setdefault(
            qi.photo_id,
            {
                "photo_id": qi.photo_id,
                "photo_name": qi.photo_name,
                "status": "pending",
                "created_orders": 0,
                "failed_orders": 0,
                "pending_orders": 0,
                "paused_orders": 0,
                "cancelled_orders": 0,
                "errors": [],
                "orders": [],
                "metrics": qi.metrics_snapshot,
            },
        )
        mode = qi.mode_config or {}
        allocs = mode.get("group_allocations") or []
        if isinstance(allocs, list) and allocs:
            qty = sum(max(0, int(a.get("count") or 0)) for a in allocs if isinstance(a, dict))
        else:
            qty = int(mode.get("order_num") or mode.get("comment_count") or 0)
        goods_name = (
            mode.get("goods_display_name")
            or mode.get("packaging_kind")
            or f"商品#{qi.yunyeka_goods_id}"
        )
        entry["orders"].append(
            {
                "queue_id": qi.id,
                "packaging_order_id": qi.packaging_order_id,
                "goods_id": qi.yunyeka_goods_id,
                "goods_name": goods_name,
                "packaging_kind": mode.get("packaging_kind"),
                "qty": qty,
                "status": qi.status,
                "error": qi.error_message,
            }
        )
        if qi.status == "succeeded":
            succeeded_orders += 1
            ordered_pids.add(qi.photo_id)
            entry["created_orders"] += 1
        elif qi.status == "failed":
            failed_orders += 1
            entry["failed_orders"] += 1
            if qi.error_message and qi.error_message not in entry["errors"]:
                entry["errors"].append(qi.error_message)
        elif qi.status in ("pending", "processing"):
            pending_count += 1
            entry["pending_orders"] += 1
        elif qi.status == "paused_balance":
            paused_count += 1
            entry["paused_orders"] += 1
            if qi.error_message and qi.error_message not in entry["errors"]:
                entry["errors"].append(qi.error_message)
        elif qi.status == "cancelled":
            entry["cancelled_orders"] += 1
            if qi.error_message and qi.error_message not in entry["errors"]:
                entry["errors"].append(qi.error_message)

    details: list[dict[str, Any]] = []
    for entry in by_pid.values():
        c_cnt = entry["created_orders"]
        f_cnt = entry["failed_orders"]
        p_cnt = entry["pending_orders"]
        z_cnt = entry["paused_orders"]
        x_cnt = entry["cancelled_orders"]
        if p_cnt > 0 and c_cnt == 0 and f_cnt == 0:
            entry["status"] = "pending"
        elif z_cnt > 0 and c_cnt == 0:
            entry["status"] = "paused_balance"
        elif c_cnt > 0 and f_cnt == 0 and z_cnt == 0 and p_cnt == 0:
            entry["status"] = "ordered"
        elif c_cnt > 0:
            entry["status"] = "partial"
        elif x_cnt > 0 and f_cnt == 0:
            entry["status"] = "cancelled"
        else:
            entry["status"] = "failed"
        details.append(entry)

    return details, {
        "ordered_material_count": len(ordered_pids),
        "succeeded_orders": succeeded_orders,
        "failed_orders": failed_orders,
        "pending_count": pending_count,
        "paused_count": paused_count,
    }


def _sync_run_progress_from_queue(db: Session, run_id: int | None) -> None:
    if run_id is None:
        return
    run_obj = db.scalar(select(AutoPackagingRun).where(AutoPackagingRun.id == run_id))
    if run_obj is None:
        return
    q_items = list(
        db.scalars(
            select(AutoPackagingQueueItem)
            .where(AutoPackagingQueueItem.run_id == run_id)
            .order_by(AutoPackagingQueueItem.sort_order.asc(), AutoPackagingQueueItem.id.asc())
        ).all()
    )
    if not q_items:
        return

    details, counts = build_run_details_from_queue_items(q_items)
    succeeded_orders = counts["succeeded_orders"]
    failed_orders = counts["failed_orders"]
    pending_count = counts["pending_count"]
    paused_count = counts["paused_count"]

    run_obj.ordered_material_count = counts["ordered_material_count"]
    run_obj.created_order_count = succeeded_orders
    run_obj.failed_order_count = failed_orders
    run_obj.details = details

    if paused_count > 0:
        run_obj.status = "paused_balance"
    elif pending_count > 0:
        run_obj.status = "running"
    else:
        now = utcnow_naive()
        run_obj.finished_at = now
        if failed_orders > 0 or (run_obj.error_message and run_obj.error_message.strip()):
            run_obj.status = "partial" if succeeded_orders > 0 else "failed"
        else:
            run_obj.status = "success"
        rule_obj = db.scalar(
            select(AutoPackagingRule).where(AutoPackagingRule.id == run_obj.rule_id)
        )
        if rule_obj is not None:
            rule_obj.last_run_status = run_obj.status
            rule_obj.last_run_at = now


def process_auto_packaging_queue(
    db: Session,
    *,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    max_items: int | None = None,
) -> dict[str, int]:
    if not _QUEUE_WORKER_LOCK.acquire(blocking=False):
        return {"processed": 0, "succeeded": 0, "failed": 0, "paused": 0, "skipped_locked": 1}

    sleeper = sleep_fn or time.sleep
    processed = 0
    succeeded = 0
    failed = 0
    paused = 0
    placed_any = False

    try:
        while max_items is None or processed < max_items:
            q_item = db.scalar(
                select(AutoPackagingQueueItem)
                .where(AutoPackagingQueueItem.status == "pending")
                .order_by(AutoPackagingQueueItem.id.asc())
                .limit(1)
            )
            if q_item is None:
                break

            if placed_any:
                delay = random.uniform(5.0, 10.0)
                sleeper(delay)

            rule = db.scalar(
                select(AutoPackagingRule).where(AutoPackagingRule.id == q_item.rule_id)
            )
            run_obj = (
                db.scalar(
                    select(AutoPackagingRun).where(AutoPackagingRun.id == q_item.run_id)
                )
                if q_item.run_id is not None
                else None
            )
            is_manual_run = run_obj is not None and run_obj.trigger_type == "manual"
            if rule is None or (not rule.enabled and not is_manual_run):
                q_item.status = "cancelled"
                q_item.error_message = "规则已停用或删除"
                q_item.processed_at = utcnow_naive()
                db.commit()
                _sync_run_progress_from_queue(db, q_item.run_id)
                db.commit()
                processed += 1
                continue

            # Pre-order live Yunyeka balance verification
            balance = _fetch_yunyeka_balance(db, http_client=http_client)
            global_enabled, global_threshold, global_feishu_gids = _load_global_balance_alert_config(
                db
            )
            est_cost = Decimal(q_item.estimated_cost or Decimal("0.00"))
            required = est_cost
            if global_enabled and global_threshold > required:
                required = global_threshold

            if balance is not None and balance < required:
                reason = (
                    f"嗨创当前余额 ¥{balance} 不足（需 ¥{required}），"
                    f"已暂停该笔及后续排队订单，待余额恢复后自动续单"
                )
                paused = _pause_queue_for_balance(
                    db,
                    current_item=q_item,
                    rule=rule,
                    run_entry=run_obj,
                    balance=balance,
                    required_amount=required,
                    global_enabled=global_enabled,
                    global_threshold=global_threshold,
                    global_feishu_gids=global_feishu_gids,
                    reason_msg=reason,
                    http_client=http_client,
                )
                break

            q_item.status = "processing"
            db.commit()

            mode = q_item.mode_config or {}
            goods_id = mode.get("yunyeka_goods_id")
            pkg_kind = mode.get("packaging_kind")
            group_allocs = mode.get("group_allocations")
            order_num = mode.get("order_num")
            comment_count = mode.get("comment_count")

            order_obj = None
            err_msg: str | None = None
            try:
                order_obj = create_packaging_order(
                    db,
                    material_id=q_item.material_id,
                    photo_id=q_item.photo_id,
                    package_type="crude",
                    packaging_kind=pkg_kind,
                    group_allocations=group_allocs,
                    comment_count=comment_count,
                    yunyeka_goods_id=goods_id,
                    order_num=order_num,
                    explicit_packaging_kind=True,
                    auto_tag=False,
                    auto_rule_id=rule.id,
                    auto_reply_enabled=rule.auto_reply_enabled,
                    user_id=rule.created_by,
                    http_client=http_client,
                )
                if order_obj.status == "failed":
                    err_msg = order_obj.error_message or "嗨创下单失败"
            except Exception as exc:
                err_msg = str(exc)

            if err_msg and _is_insufficient_balance_error(err_msg):
                latest_bal = _fetch_yunyeka_balance(db, http_client=http_client)
                reason = (
                    f"嗨创下单返回余额不足（{err_msg}），"
                    f"已暂停该笔及后续排队订单，待余额恢复后自动续单"
                )
                paused = _pause_queue_for_balance(
                    db,
                    current_item=q_item,
                    rule=rule,
                    run_entry=run_obj,
                    balance=latest_bal if latest_bal is not None else balance,
                    required_amount=required,
                    global_enabled=global_enabled,
                    global_threshold=global_threshold,
                    global_feishu_gids=global_feishu_gids,
                    reason_msg=reason,
                    http_client=http_client,
                )
                break

            now = utcnow_naive()
            q_item.processed_at = now
            if order_obj is not None:
                q_item.packaging_order_id = order_obj.id

            if err_msg:
                q_item.status = "failed"
                q_item.error_message = err_msg[:1000]
                failed += 1
            else:
                q_item.status = "succeeded"
                q_item.error_message = None
                succeeded += 1
                if _get_balance_alert_sent(db):
                    _set_balance_alert_sent(db, False)

            processed += 1
            placed_any = True
            db.commit()

            # Trigger auto-tagging once all modes for this material in the run finish
            if q_item.run_id is not None:
                remaining_for_mat = int(
                    db.scalar(
                        select(func.count())
                        .select_from(AutoPackagingQueueItem)
                        .where(
                            AutoPackagingQueueItem.run_id == q_item.run_id,
                            AutoPackagingQueueItem.material_id == q_item.material_id,
                            AutoPackagingQueueItem.status.in_(
                                ("pending", "processing", "paused_balance")
                            ),
                        )
                    )
                    or 0
                )
                if remaining_for_mat == 0:
                    mat_succeeded = int(
                        db.scalar(
                            select(func.count())
                            .select_from(AutoPackagingQueueItem)
                            .where(
                                AutoPackagingQueueItem.run_id == q_item.run_id,
                                AutoPackagingQueueItem.material_id == q_item.material_id,
                                AutoPackagingQueueItem.status == "succeeded",
                            )
                        )
                        or 0
                    )
                    if mat_succeeded > 0:
                        try:
                            run_async_tag_material_by_id(q_item.material_id)
                        except Exception:
                            logger.exception(
                                "Auto rule async tagging error for material_id=%s",
                                q_item.material_id,
                            )

            _sync_run_progress_from_queue(db, q_item.run_id)
            db.commit()

        return {
            "processed": processed,
            "succeeded": succeeded,
            "failed": failed,
            "paused": paused,
            "skipped_locked": 0,
        }
    finally:
        _QUEUE_WORKER_LOCK.release()


def trigger_queue_worker_async() -> bool:
    def _runner() -> None:
        db = database_module.SessionLocal()
        try:
            process_auto_packaging_queue(db)
        except Exception:
            logger.exception("Background auto packaging queue worker failed")
        finally:
            db.close()

    t = threading.Thread(target=_runner, name="auto-packaging-queue-worker", daemon=True)
    t.start()
    return True


def check_and_resume_paused_queue(
    db: Session,
    *,
    http_client: httpx.Client | None = None,
    trigger_worker: bool = True,
) -> dict[str, Any]:
    paused_items = list(
        db.scalars(
            select(AutoPackagingQueueItem)
            .where(AutoPackagingQueueItem.status == "paused_balance")
            .order_by(AutoPackagingQueueItem.id.asc())
        ).all()
    )
    paused_rules = list(
        db.scalars(
            select(AutoPackagingRule)
            .where(AutoPackagingRule.last_run_status == "paused_balance")
            .order_by(AutoPackagingRule.id.asc())
        ).all()
    )
    if not paused_items and not paused_rules:
        return {"paused": 0, "paused_rules": 0, "resumed": 0, "resumed_rules": 0}

    balance = _fetch_yunyeka_balance(db, http_client=http_client)
    global_enabled, global_threshold, _ = _load_global_balance_alert_config(db)
    first_cost = (
        Decimal(paused_items[0].estimated_cost or Decimal("0.00"))
        if paused_items
        else Decimal("0.00")
    )
    required = first_cost
    if global_enabled and global_threshold > required:
        required = global_threshold

    if balance is None or balance < required:
        return {
            "paused": len(paused_items),
            "paused_rules": len(paused_rules),
            "resumed": 0,
            "resumed_rules": 0,
            "balance": str(balance),
        }

    resumed = 0
    resumed_rules = 0
    touched_rule_ids: set[int] = set()
    touched_run_ids: set[int] = set()
    now = utcnow_naive()
    for qi in paused_items:
        rule = db.scalar(
            select(AutoPackagingRule).where(AutoPackagingRule.id == qi.rule_id)
        )
        run_for_item = (
            db.scalar(select(AutoPackagingRun).where(AutoPackagingRun.id == qi.run_id))
            if qi.run_id is not None
            else None
        )
        is_manual_run = run_for_item is not None and run_for_item.trigger_type == "manual"
        if rule is None or (not rule.enabled and not is_manual_run):
            qi.status = "cancelled"
            qi.error_message = "规则已停用或删除"
            qi.processed_at = now
            continue
        qi.status = "pending"
        qi.error_message = None
        resumed += 1
        touched_rule_ids.add(qi.rule_id)
        if qi.run_id is not None:
            touched_run_ids.add(qi.run_id)

    for rid in touched_rule_ids:
        r_obj = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rid))
        if r_obj is not None and r_obj.last_run_status == "paused_balance":
            r_obj.last_run_status = "running"
            r_obj.last_error = None
    for run_id in touched_run_ids:
        run_obj = db.scalar(select(AutoPackagingRun).where(AutoPackagingRun.id == run_id))
        if run_obj is not None and run_obj.status == "paused_balance":
            run_obj.status = "running"
            run_obj.error_message = None
            run_obj.finished_at = None

    # Also resume rules paused before enqueuing (0 queue items, e.g. stopped by global guard)
    for r_obj in paused_rules:
        if r_obj.id in touched_rule_ids:
            continue
        r_obj.last_error = None
        if r_obj.enabled:
            r_obj.last_run_status = "pending"
            r_obj.next_run_at = now
        else:
            r_obj.last_run_status = None
        paused_runs = list(
            db.scalars(
                select(AutoPackagingRun).where(
                    AutoPackagingRun.rule_id == r_obj.id,
                    AutoPackagingRun.status == "paused_balance",
                )
            ).all()
        )
        for pr in paused_runs:
            pr.status = "completed"
            pr.error_message = "嗨创余额已恢复，系统已自动触发续跑"
        resumed_rules += 1

    _set_balance_alert_sent(db, False)
    db.commit()

    if resumed > 0 and trigger_worker:
        trigger_queue_worker_async()
    return {
        "paused": len(paused_items),
        "paused_rules": len(paused_rules),
        "resumed": resumed,
        "resumed_rules": resumed_rules,
        "balance": str(balance),
    }


def execute_auto_rule(
    db: Session,
    rule: AutoPackagingRule,
    *,
    trigger_type: str = "scheduled",
    http_client: httpx.Client | None = None,
    async_queue: bool = True,
    sleep_fn: Callable[[float], None] | None = None,
) -> AutoPackagingRun:
    started_at = utcnow_naive()
    run_entry = AutoPackagingRun(
        rule_id=rule.id,
        trigger_type=trigger_type,
        status="running",
        started_at=started_at,
    )
    db.add(run_entry)
    db.commit()
    db.refresh(run_entry)

    interval_mins = max(30, int(rule.interval_minutes or 30))
    balance = _fetch_yunyeka_balance(db, http_client=http_client)
    run_entry.balance_snapshot = balance

    # 1. Global balance guard check (configured in System Settings)
    global_enabled, global_threshold, global_feishu_gids = _load_global_balance_alert_config(db)
    if (
        global_enabled
        and global_threshold > Decimal("0")
        and balance is not None
        and balance < global_threshold
    ):
        msg = (
            f"嗨创当前余额 ¥{balance} 低于系统最低余额保护（¥{global_threshold}），"
            f"已暂停规则「{rule.name}」本轮下单，待余额恢复后自动继续"
        )
        rule.last_run_at = started_at
        rule.next_run_at = started_at + timedelta(minutes=interval_mins)
        _pause_queue_for_balance(
            db,
            current_item=None,
            rule=rule,
            run_entry=run_entry,
            balance=balance,
            required_amount=global_threshold,
            global_enabled=global_enabled,
            global_threshold=global_threshold,
            global_feishu_gids=global_feishu_gids,
            reason_msg=msg,
            http_client=http_client,
        )
        db.refresh(run_entry)
        return run_entry

    # 2. Scan ALL matching candidates (no per-run / per-day cap)
    try:
        scan = scan_rule_candidates(db, rule, http_client=http_client)
    except Exception as exc:
        err = str(exc)[:1500]
        rule.last_run_at = started_at
        rule.next_run_at = started_at + timedelta(minutes=interval_mins)
        rule.last_run_status = "failed"
        rule.last_error = err
        run_entry.status = "failed"
        run_entry.error_message = err
        run_entry.finished_at = utcnow_naive()
        db.commit()
        db.refresh(run_entry)
        create_in_app_notification(
            db,
            category="auto_packaging_error",
            level="error",
            title=f"自动化包装扫描异常 · {rule.name}",
            content=f"规则「{rule.name}」扫描素材失败：{err[:300]}",
            brand_id=rule.brand_id,
            user_id=rule.created_by,
            rule_id=rule.id,
            target_path="/materials?tab=automation",
        )
        return run_entry

    target_items = scan["matched_items"]
    run_entry.scanned_count = scan["scanned_count"]
    run_entry.skipped_packaged_count = scan["skipped_packaged_count"]
    run_entry.matched_count = len(target_items)
    run_entry.estimated_cost = (
        scan["estimated_cost_per_material"] * Decimal(len(target_items))
    ).quantize(Decimal("0.01"))

    # 3. Ingest & fetch short URLs grouped by oauth_account_id
    grouped_pids: dict[tuple[int | None, str | None], list[str]] = {}
    for item in target_items:
        key = (item.get("oauth_account_id"), item.get("advertiser_id"))
        grouped_pids.setdefault(key, []).append(item["photo_id"])

    material_map: dict[str, Material] = {}
    lookup_errors: dict[str, str] = {}
    pre_details: list[dict[str, Any]] = []
    for (acc_id, adv_id), pids in grouped_pids.items():
        try:
            lookup_res = batch_lookup_materials(
                db,
                pids,
                advertiser_id=adv_id,
                brand_id=rule.brand_id,
                spu_id=getattr(rule, "spu_id", None),
                oauth_account_id=acc_id,
                created_by=rule.created_by,
                http_client=http_client,
            )
            for mat in lookup_res.get("items") or []:
                material_map[mat.photo_id] = mat
            for err_pid, err_msg in (lookup_res.get("errors") or {}).items():
                lookup_errors[str(err_pid)] = str(err_msg)
        except Exception as exc:
            for pid in pids:
                pre_details.append(
                    {"photo_id": pid, "status": "lookup_failed", "error": str(exc)}
                )

    # 4. Sync metrics snapshot onto ingested materials & enqueue serial orders
    metrics_now = utcnow_naive()
    for item in target_items:
        pid = item["photo_id"]
        mat = material_map.get(pid)
        if mat is not None and isinstance(item.get("metrics"), dict):
            mat.metrics_snapshot = dict(item["metrics"])
            mat.metrics_updated_at = metrics_now

    enqueued_count = 0
    failed_pre_orders = 0
    sort_seq = 0
    for item in target_items:
        pid = item["photo_id"]
        mat = material_map.get(pid)
        if mat is None:
            continue
        if not mat.short_url:
            err_text = lookup_errors.get(pid)
            if _is_permanent_short_url_unavailable_error(err_text):
                mat.visibility_status = "hidden"
                mat.visibility_updated_at = utcnow_naive()
                pre_details.append(
                    {
                        "photo_id": pid,
                        "photo_name": mat.photo_name,
                        "status": "skipped_unavailable",
                        "note": "视频在快手主页已屏蔽或不可见，已自动跳过",
                        "metrics": item.get("metrics"),
                    }
                )
                continue
            failed_pre_orders += 1
            pre_details.append(
                {
                    "photo_id": pid,
                    "photo_name": mat.photo_name,
                    "status": "no_short_url",
                    "error": err_text or "未能获取快手短链",
                    "metrics": item.get("metrics"),
                }
            )
            continue

        for mode in rule.modes_config or []:
            goods_id = mode.get("yunyeka_goods_id")
            if goods_id is None:
                continue
            existing_q = db.scalar(
                select(AutoPackagingQueueItem.id).where(
                    AutoPackagingQueueItem.material_id == mat.id,
                    AutoPackagingQueueItem.yunyeka_goods_id == int(goods_id),
                    AutoPackagingQueueItem.status.in_(
                        ("pending", "processing", "paused_balance")
                    ),
                )
            )
            if existing_q is not None:
                continue
            sort_seq += 1
            q_item = AutoPackagingQueueItem(
                rule_id=rule.id,
                run_id=run_entry.id,
                material_id=mat.id,
                photo_id=pid,
                photo_name=mat.photo_name,
                yunyeka_goods_id=int(goods_id),
                mode_config=dict(mode),
                estimated_cost=_estimate_single_mode_cost(db, mode),
                sort_order=sort_seq,
                status="pending",
                metrics_snapshot=item.get("metrics"),
            )
            db.add(q_item)
            enqueued_count += 1

    finished_at = utcnow_naive()
    rule.last_run_at = finished_at
    rule.next_run_at = finished_at + timedelta(minutes=interval_mins)
    rule.last_error = "; ".join(scan["errors"])[:1000] if scan["errors"] else None

    if enqueued_count > 0:
        try:
            run_entry.status = "running"
            run_entry.failed_order_count = failed_pre_orders
            run_entry.details = pre_details
            run_entry.error_message = rule.last_error
            rule.last_run_status = "running"
            db.commit()
            db.refresh(run_entry)
        except Exception as exc:
            db.rollback()
            err_msg = f"入队写入失败：{str(exc)[:1400]}"
            logger.exception("Failed to enqueue auto packaging items for rule_id=%s", rule.id)
            run_entry = db.scalar(
                select(AutoPackagingRun).where(AutoPackagingRun.id == run_entry.id)
            ) or run_entry
            rule_obj = db.scalar(
                select(AutoPackagingRule).where(AutoPackagingRule.id == rule.id)
            ) or rule
            run_entry.status = "failed"
            run_entry.error_message = err_msg
            run_entry.finished_at = utcnow_naive()
            rule_obj.last_run_status = "failed"
            rule_obj.last_error = err_msg[:1000]
            db.commit()
            db.refresh(run_entry)
            return run_entry
        if async_queue:
            trigger_queue_worker_async()
        else:
            process_auto_packaging_queue(
                db, http_client=http_client, sleep_fn=sleep_fn
            )
            db.refresh(run_entry)
        return run_entry

    # No queueable items
    run_status = "success"
    if failed_pre_orders > 0 or scan["errors"]:
        run_status = "failed" if (scan["errors"] and not target_items) or failed_pre_orders > 0 else "partial"

    rule.last_run_status = run_status
    run_entry.status = run_status
    run_entry.ordered_material_count = 0
    run_entry.created_order_count = 0
    run_entry.failed_order_count = failed_pre_orders
    run_entry.details = pre_details
    run_entry.error_message = rule.last_error
    run_entry.finished_at = finished_at
    db.commit()
    db.refresh(run_entry)

    if failed_pre_orders > 0 or scan["errors"]:
        create_in_app_notification(
            db,
            category="auto_packaging_error",
            level="error",
            title=f"自动化包装执行异常 · {rule.name}",
            content=f"扫描 {run_entry.scanned_count} 条，异常：{rule.last_error or '无可用短链'}",
            brand_id=rule.brand_id,
            user_id=rule.created_by,
            rule_id=rule.id,
            target_path="/materials?tab=automation",
        )
    return run_entry


def run_due_auto_packaging_rules(
    db: Session, *, http_client: httpx.Client | None = None
) -> dict[str, int]:
    if not _AUTO_PKG_LOCK.acquire(blocking=False):
        return {"executed": 0, "skipped_locked": 1}
    try:
        from sqlalchemy import or_
        from app.core.rbac import get_demo_brand_ids

        check_and_resume_paused_queue(db, http_client=http_client, trigger_worker=True)
        now = utcnow_naive()
        demo_ids = get_demo_brand_ids(db)
        rule_stmt = select(AutoPackagingRule).where(
            AutoPackagingRule.enabled.is_(True),
            (AutoPackagingRule.next_run_at.is_(None))
            | (AutoPackagingRule.next_run_at <= now),
        )
        if demo_ids:
            rule_stmt = rule_stmt.where(
                or_(AutoPackagingRule.brand_id.is_(None), AutoPackagingRule.brand_id.notin_(demo_ids))
            )
        rules = list(db.scalars(rule_stmt.order_by(AutoPackagingRule.id.asc())).all())
        executed = 0
        for rule in rules:
            execute_auto_rule(
                db, rule, trigger_type="scheduled", http_client=http_client, async_queue=True
            )
            executed += 1
        return {"executed": executed, "skipped_locked": 0}
    finally:
        _AUTO_PKG_LOCK.release()
