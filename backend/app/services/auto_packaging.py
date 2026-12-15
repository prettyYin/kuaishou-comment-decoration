from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.base import utcnow_naive
from app.models.packaging import (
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
from app.services.kuaishou_rename import browse_esp_video_library
from app.services.notifications import create_in_app_notification
from app.services.packaging import (
    batch_lookup_materials,
    create_packaging_order,
    run_async_tag_material_by_id,
)

logger = logging.getLogger(__name__)

_AUTO_PKG_LOCK = threading.Lock()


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
    return None, None, max(1, int(rule.recent_days or 7))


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


def _today_start_naive() -> datetime:
    now = utcnow_naive()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def get_rule_today_ordered_count(db: Session, rule_id: int) -> int:
    start_dt = _today_start_naive()
    cnt = db.scalar(
        select(func.count(func.distinct(PackagingOrder.material_id))).where(
            PackagingOrder.auto_rule_id == rule_id,
            PackagingOrder.status != "failed",
            PackagingOrder.created_at >= start_dt,
        )
    )
    return int(cnt or 0)


def scan_rule_candidates(
    db: Session,
    rule: AutoPackagingRule,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    start_date, end_date, days = _resolve_rule_date_window(rule)
    account_ids = [int(aid) for aid in (rule.oauth_account_ids or []) if aid is not None]

    raw_by_pid: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    for acc_id in account_ids:
        page_num = 1
        while page_num <= 10:
            try:
                res = browse_esp_video_library(
                    db,
                    oauth_account_id=acc_id,
                    brand_id=rule.brand_id,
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
            for item in page_items:
                pid = str(item.get("photo_id") or "").strip()
                if pid and pid not in raw_by_pid:
                    copied = dict(item)
                    copied["oauth_account_id"] = acc_id
                    raw_by_pid[pid] = copied

            total = int(res.get("total") or 0)
            if len(page_items) < 50 or page_num * 50 >= total:
                break
            page_num += 1

    all_pids = list(raw_by_pid.keys())
    existing_mats: dict[str, Material] = {}
    active_order_pids: set[str] = set()
    if all_pids:
        for m in db.scalars(select(Material).where(Material.photo_id.in_(all_pids))).all():
            existing_mats[m.photo_id] = m
        active_order_pids = set(
            db.scalars(
                select(PackagingOrder.photo_id).where(
                    PackagingOrder.photo_id.in_(all_pids),
                    PackagingOrder.status.notin_(("failed", "refunded")),
                )
            ).all()
        )

    skipped_packaged = 0
    matched_items: list[dict[str, Any]] = []
    for pid, item in raw_by_pid.items():
        tags = [str(t).strip() for t in (item.get("photo_tag") or []) if t is not None]
        mat = existing_mats.get(pid)
        is_already_packaged = (
            "已包装" in tags
            or pid in active_order_pids
            or (mat is not None and (mat.is_packaged or mat.rename_status == "success"))
        )
        if is_already_packaged:
            skipped_packaged += 1
            continue

        if _match_keywords(item.get("photo_name"), rule.include_keywords, rule.exclude_keywords):
            matched_items.append(item)

    cost_per_mat = _estimate_modes_cost_per_material(db, rule.modes_config)
    total_est = (cost_per_mat * Decimal(len(matched_items))).quantize(Decimal("0.01"))

    return {
        "scanned_count": len(all_pids),
        "skipped_packaged_count": skipped_packaged,
        "matched_items": matched_items,
        "estimated_cost_per_material": cost_per_mat,
        "total_estimated_cost": total_est,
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
        "items": [
            {
                "photo_id": m["photo_id"],
                "photo_name": m.get("photo_name"),
                "advertiser_id": m.get("advertiser_id"),
                "oauth_account_id": m.get("oauth_account_id"),
                "create_time": m.get("create_time"),
                "cover_url": m.get("cover_url"),
                "already_in_ledger": bool(m.get("already_in_ledger")),
            }
            for m in matched
        ],
        "errors": scan["errors"],
    }


def execute_auto_rule(
    db: Session,
    rule: AutoPackagingRule,
    *,
    trigger_type: str = "scheduled",
    http_client: httpx.Client | None = None,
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

    balance = _fetch_yunyeka_balance(db, http_client=http_client)
    run_entry.balance_snapshot = balance

    # 1. Balance guard check
    rule_guard = Decimal(str(rule.min_balance_guard or 0))
    global_enabled, global_threshold, global_feishu_gids = _load_global_balance_alert_config(db)
    effective_guard = max(rule_guard, global_threshold) if global_enabled else rule_guard
    if effective_guard > Decimal("0") and balance is not None and balance < effective_guard:
        msg = (
            f"嗨创当前余额 ¥{balance} 低于最低余额保护（¥{effective_guard}），"
            f"规则「{rule.name}」已自动暂停"
        )
        rule.enabled = False
        rule.last_run_at = started_at
        rule.next_run_at = None
        rule.last_run_status = "paused_balance"
        rule.last_error = msg
        run_entry.status = "paused_balance"
        run_entry.error_message = msg
        run_entry.finished_at = utcnow_naive()
        db.commit()
        db.refresh(run_entry)
        create_in_app_notification(
            db,
            category="balance_low",
            level="warning",
            title=f"嗨创余额不足，已暂停规则「{rule.name}」",
            content=msg,
            brand_id=rule.brand_id,
            user_id=rule.created_by,
            rule_id=rule.id,
            target_path="/materials?tab=automation",
            meta={"balance": str(balance), "threshold": str(effective_guard)},
        )
        rule_gids = _get_rule_feishu_group_ids(rule)
        target_feishu_gids = (
            global_feishu_gids
            if (global_enabled and global_feishu_gids)
            else rule_gids
        )
        if target_feishu_gids and (global_enabled or rule_gids):
            for gid in target_feishu_gids:
                send_group_text_notification(
                    db,
                    gid,
                    title=f"嗨创余额不足提醒 · {rule.name}",
                    lines=[
                        f"**当前嗨创余额**：¥{balance}",
                        f"**最低余额提醒阈值**：¥{effective_guard}",
                        "**处理结果**：已自动暂停该自动化规则，请充值后重新开启。",
                    ],
                    http_client=http_client,
                )
        return run_entry

    # 2. Daily & per-run quota check
    today_ordered = get_rule_today_ordered_count(db, rule.id)
    remaining_today = max(0, int(rule.max_materials_per_day or 0) - today_ordered)
    cap = min(max(1, int(rule.max_materials_per_run or 1)), remaining_today)

    if cap <= 0:
        msg = f"今日已达到每日上限（{rule.max_materials_per_day} 条），本轮跳过执行"
        rule.last_run_at = started_at
        rule.next_run_at = started_at + timedelta(minutes=max(5, int(rule.interval_minutes or 30)))
        rule.last_run_status = "success"
        rule.last_error = None
        run_entry.status = "success"
        run_entry.error_message = msg
        run_entry.finished_at = utcnow_naive()
        db.commit()
        db.refresh(run_entry)
        return run_entry

    # 3. Scan candidates
    try:
        scan = scan_rule_candidates(db, rule, http_client=http_client)
    except Exception as exc:
        err = str(exc)[:1500]
        rule.last_run_at = started_at
        rule.next_run_at = started_at + timedelta(minutes=max(5, int(rule.interval_minutes or 30)))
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

    matched_items = scan["matched_items"]
    run_entry.scanned_count = scan["scanned_count"]
    run_entry.skipped_packaged_count = scan["skipped_packaged_count"]
    run_entry.matched_count = len(matched_items)
    target_items = matched_items[:cap]
    run_entry.estimated_cost = (
        scan["estimated_cost_per_material"] * Decimal(len(target_items))
    ).quantize(Decimal("0.01"))

    # 4. Ingest & fetch short URLs grouped by oauth_account_id
    grouped_pids: dict[tuple[int | None, str | None], list[str]] = {}
    for item in target_items:
        key = (item.get("oauth_account_id"), item.get("advertiser_id"))
        grouped_pids.setdefault(key, []).append(item["photo_id"])

    material_map: dict[str, Material] = {}
    details: list[dict[str, Any]] = []
    for (acc_id, adv_id), pids in grouped_pids.items():
        try:
            lookup_res = batch_lookup_materials(
                db,
                pids,
                advertiser_id=adv_id,
                brand_id=rule.brand_id,
                oauth_account_id=acc_id,
                created_by=rule.created_by,
                http_client=http_client,
            )
            for mat in lookup_res.get("items") or []:
                material_map[mat.photo_id] = mat
        except Exception as exc:
            for pid in pids:
                details.append({"photo_id": pid, "status": "lookup_failed", "error": str(exc)})

    # 5. Create packaging orders & trigger async tagging
    ordered_materials = 0
    created_orders = 0
    failed_orders = 0
    for item in target_items:
        pid = item["photo_id"]
        mat = material_map.get(pid)
        if mat is None:
            continue
        if not mat.short_url:
            failed_orders += 1
            details.append(
                {
                    "photo_id": pid,
                    "photo_name": mat.photo_name,
                    "status": "no_short_url",
                    "error": "未能获取快手短链",
                }
            )
            continue

        mat_created = 0
        mat_errors: list[str] = []
        for mode in rule.modes_config or []:
            goods_id = mode.get("yunyeka_goods_id")
            pkg_kind = mode.get("packaging_kind")
            group_allocs = mode.get("group_allocations")
            order_num = mode.get("order_num")
            comment_count = mode.get("comment_count")
            try:
                order = create_packaging_order(
                    db,
                    material_id=mat.id,
                    photo_id=pid,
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
                if order.status == "failed":
                    failed_orders += 1
                    mat_errors.append(order.error_message or "嗨创下单失败")
                else:
                    created_orders += 1
                    mat_created += 1
            except Exception as exc:
                failed_orders += 1
                mat_errors.append(str(exc))

        if mat_created > 0:
            ordered_materials += 1
            try:
                run_async_tag_material_by_id(mat.id)
            except Exception:
                logger.exception("Auto rule async tagging error for material_id=%s", mat.id)

        details.append(
            {
                "photo_id": pid,
                "photo_name": mat.photo_name,
                "status": "ordered" if mat_created > 0 and not mat_errors else ("partial" if mat_created > 0 else "failed"),
                "created_orders": mat_created,
                "errors": mat_errors,
            }
        )

    finished_at = utcnow_naive()
    run_status = "success"
    if failed_orders > 0 or scan["errors"]:
        run_status = "partial" if created_orders > 0 or not target_items else "failed"

    rule.last_run_at = finished_at
    rule.next_run_at = finished_at + timedelta(minutes=max(5, int(rule.interval_minutes or 30)))
    rule.last_run_status = run_status
    rule.last_error = "; ".join(scan["errors"])[:1000] if scan["errors"] else None

    run_entry.status = run_status
    run_entry.ordered_material_count = ordered_materials
    run_entry.created_order_count = created_orders
    run_entry.failed_order_count = failed_orders
    run_entry.details = details
    run_entry.error_message = rule.last_error
    run_entry.finished_at = finished_at
    db.commit()
    db.refresh(run_entry)

    if ordered_materials > 0 or failed_orders > 0 or scan["errors"]:
        if ordered_materials == 0 and (failed_orders > 0 or scan["errors"]):
            notif_level = "error"
            notif_cat = "auto_packaging_error"
            notif_title = f"自动化包装执行异常 · {rule.name}"
            notif_target = "/materials?tab=automation"
        elif failed_orders > 0 or scan["errors"]:
            notif_level = "warning"
            notif_cat = "auto_packaging_error"
            notif_title = f"自动化包装部分完成 · {rule.name}"
            notif_target = "/materials?tab=orders"
        else:
            notif_level = "success"
            notif_cat = "auto_packaging_run"
            notif_title = f"自动化包装执行完成 · {rule.name}"
            notif_target = "/materials?tab=orders"

        summary_parts = [
            f"扫描 {run_entry.scanned_count} 条（命中 {run_entry.matched_count} 条，跳过已包装 {run_entry.skipped_packaged_count} 条）",
            f"本轮下单 {ordered_materials} 条素材 / 创建 {created_orders} 笔订单 / 失败 {failed_orders} 笔",
            f"当前嗨创余额 {f'¥{balance}' if balance is not None else '未知'}",
        ]
        if rule.last_error:
            summary_parts.append(f"异常：{rule.last_error[:180]}")

        create_in_app_notification(
            db,
            category=notif_cat,
            level=notif_level,
            title=notif_title,
            content="；".join(summary_parts),
            brand_id=rule.brand_id,
            user_id=rule.created_by,
            rule_id=rule.id,
            target_path=notif_target,
            meta={
                "run_id": run_entry.id,
                "ordered_materials": ordered_materials,
                "created_orders": created_orders,
                "failed_orders": failed_orders,
            },
        )

    return run_entry


def run_due_auto_packaging_rules(
    db: Session, *, http_client: httpx.Client | None = None
) -> dict[str, int]:
    if not _AUTO_PKG_LOCK.acquire(blocking=False):
        return {"executed": 0, "skipped_locked": 1}
    try:
        now = utcnow_naive()
        rules = list(
            db.scalars(
                select(AutoPackagingRule)
                .where(
                    AutoPackagingRule.enabled.is_(True),
                    (AutoPackagingRule.next_run_at.is_(None))
                    | (AutoPackagingRule.next_run_at <= now),
                )
                .order_by(AutoPackagingRule.id.asc())
            ).all()
        )
        executed = 0
        for rule in rules:
            execute_auto_rule(db, rule, trigger_type="scheduled", http_client=http_client)
            executed += 1
        return {"executed": executed, "skipped_locked": 0}
    finally:
        _AUTO_PKG_LOCK.release()
