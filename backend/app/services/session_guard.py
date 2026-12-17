from __future__ import annotations

from datetime import timedelta
from http.cookies import SimpleCookie
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utcnow_naive
from app.models.system import SystemConfig

AUTH_EXPIRED_TAG = "[登录已过期]"
RECOVERY_DISMISSED_TAG = "[已忽略]"
RECOVERY_DONE_TAG = "[已补跑成功]"

SYS_KEY_SESSION_ALERT_ENABLED = "session_alert_enabled"
SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS = "session_alert_feishu_group_ids"
SYS_KEY_SESSION_ALERT_STATE = "session_alert_state"

RECOVERY_LOOKBACK_DAYS = 7

_AUTH_EXPIRED_CODES = {
    109,
    401,
    403,
    401000,
    401001,
    401002,
    401003,
    100001,
    100002,
    100003,
    109001,
}

_AUTH_EXPIRED_PHRASES = (
    "未登录",
    "登录失效",
    "登录已过期",
    "请登录",
    "重新登录",
    "cookie 已失效",
    "cookie已失效",
    "token expired",
    "invalid token",
    "not login",
    "session expired",
    "unauthorized",
)

_ACCOUNT_KIND_META: dict[str, tuple[str, str]] = {
    "kuaishou_dsp_web": ("磁力金牛网页后台账号", "素材打「已包装」标签、同步个人主页"),
    "creator_account": ("快手创作者账号", "视频可见性删除"),
    "kuaishou_oauth": ("磁力引擎开放平台 OAuth", "直播间开/下播监控、查评论、自动回评、查点赞与视频库拉取"),
}


def is_web_auth_expired(
    status_code: int,
    body: dict[str, Any] | None = None,
    text: str = "",
) -> bool:
    if status_code in (401, 403):
        return True
    low_text = (text or "").lower()
    if "passport.kuaishou.com" in low_text:
        return True
    if isinstance(body, dict):
        for code_key in ("result", "code", "status"):
            val = body.get(code_key)
            if val is None:
                continue
            try:
                if int(val) in _AUTH_EXPIRED_CODES:
                    return True
            except (TypeError, ValueError):
                pass
        msg = " ".join(
            str(body.get(k) or "")
            for k in ("message", "msg", "error_msg", "errorMsg")
        ).lower()
        if any(p in msg for p in _AUTH_EXPIRED_PHRASES):
            return True
    return any(p in low_text for p in _AUTH_EXPIRED_PHRASES)


def is_auth_expired_error_text(err: str | None) -> bool:
    if not err:
        return False
    stripped = str(err).strip()
    if stripped.startswith(RECOVERY_DISMISSED_TAG) or stripped.startswith(RECOVERY_DONE_TAG):
        return False
    if AUTH_EXPIRED_TAG in stripped:
        return True
    low = stripped.lower()
    return any(
        kw in low
        for kw in (
            "登录已过期",
            "未登录",
            "登录失效",
            "cookie 已失效",
            "cookie已失效",
            "http 401",
            "http 403",
        )
    )


def merge_response_set_cookies(
    cookies_list: list[dict[str, Any]],
    response: httpx.Response,
) -> tuple[list[dict[str, Any]], bool]:
    """Merge Set-Cookie updates from an httpx.Response into cookie dict list."""
    updates: dict[str, tuple[str, str, str]] = {}

    raw_headers: list[str] = []
    try:
        raw_headers = list(response.headers.get_list("set-cookie"))
    except Exception:
        single = response.headers.get("set-cookie")
        if single:
            raw_headers = [single]

    for header_line in raw_headers:
        jar = SimpleCookie()
        try:
            jar.load(header_line)
        except Exception:
            continue
        for name, morsel in jar.items():
            val = str(morsel.value or "").strip()
            max_age = str(morsel.get("max-age") or "").strip()
            if not val or val.lower() == "deleted" or max_age == "0":
                continue
            domain = str(morsel.get("domain") or ".kuaishou.com").strip() or ".kuaishou.com"
            path = str(morsel.get("path") or "/").strip() or "/"
            updates[name] = (val, domain, path)

    try:
        for k, v in response.cookies.items():
            val = str(v or "").strip()
            if val and val.lower() != "deleted" and k not in updates:
                updates[k] = (val, ".kuaishou.com", "/")
    except Exception:
        pass

    if not updates:
        return cookies_list, False

    merged: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    changed = False

    for item in cookies_list:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        cname = str(item["name"]).strip()
        seen_names.add(cname)
        if cname in updates:
            new_val, new_dom, new_path = updates[cname]
            if str(item.get("value") or "") != new_val:
                changed = True
            updated_item = dict(item)
            updated_item["value"] = new_val
            if not updated_item.get("domain"):
                updated_item["domain"] = new_dom
            if not updated_item.get("path"):
                updated_item["path"] = new_path
            merged.append(updated_item)
        else:
            merged.append(dict(item))

    for cname, (new_val, new_dom, new_path) in updates.items():
        if cname not in seen_names:
            changed = True
            merged.append(
                {
                    "name": cname,
                    "value": new_val,
                    "domain": new_dom,
                    "path": new_path,
                }
            )

    return merged, changed


def get_session_alert_config(db: Session) -> tuple[bool, list[int]]:
    enabled_cfg = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_SESSION_ALERT_ENABLED)
    )
    enabled = True if enabled_cfg is None else bool(enabled_cfg.value)

    groups_cfg = db.scalar(
        select(SystemConfig).where(
            SystemConfig.key == SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS
        )
    )
    raw_ids = groups_cfg.value if groups_cfg is not None else []
    group_ids: list[int] = []
    if isinstance(raw_ids, list):
        for gid in raw_ids:
            try:
                igid = int(gid)
            except (TypeError, ValueError):
                continue
            if igid > 0 and igid not in group_ids:
                group_ids.append(igid)
    return enabled, group_ids


def _load_alert_state(db: Session) -> dict[str, dict[str, Any]]:
    cfg = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_SESSION_ALERT_STATE)
    )
    if cfg is not None and isinstance(cfg.value, dict):
        return {
            str(k): dict(v)
            for k, v in cfg.value.items()
            if isinstance(v, dict)
        }
    return {}


def _save_alert_state(db: Session, state: dict[str, dict[str, Any]]) -> None:
    now = utcnow_naive()
    cfg = db.scalar(
        select(SystemConfig).where(SystemConfig.key == SYS_KEY_SESSION_ALERT_STATE)
    )
    if cfg is None:
        cfg = SystemConfig(
            key=SYS_KEY_SESSION_ALERT_STATE,
            value=state,
            description="账号登录态告警去重状态（内部维护）",
            updated_at=now,
        )
        db.add(cfg)
    else:
        cfg.value = state
        cfg.updated_at = now
    db.commit()


def _get_admin_user_ids(db: Session) -> list[int]:
    from app.models.auth import User

    users = db.scalars(select(User).where(User.is_active.is_(True))).all()
    admin_ids: list[int] = []
    for u in users:
        role_codes = {r.code for r in (u.roles or [])}
        if role_codes & {"super_admin", "admin"}:
            admin_ids.append(u.id)
    return admin_ids


def handle_account_expired(
    db: Session,
    *,
    account_kind: str,
    account_id: int,
    label: str,
    error_msg: str,
    brand_id: int | None = None,
) -> bool:
    """Send debounced Feishu + admin in-app alert once when an account expires."""
    from app.services.feishu import format_shanghai_time, send_group_text_notification
    from app.services.notifications import create_in_app_notification

    state_key = f"{account_kind}:{account_id}"
    state = _load_alert_state(db)
    prev = state.get(state_key) or {}
    if prev.get("alerted") is True:
        if account_kind == "kuaishou_oauth":
            try:
                from app.services.live_monitor import pause_live_rooms_for_expired_oauth_account

                pause_live_rooms_for_expired_oauth_account(
                    db, account_id=account_id, label=label
                )
            except Exception:
                pass
        return False

    now = utcnow_naive()
    state[state_key] = {
        "alerted": True,
        "alerted_at": now.isoformat(),
        "last_error": str(error_msg or "")[:300],
        "label": label,
    }
    _save_alert_state(db, state)

    kind_label, impact_desc = _ACCOUNT_KIND_META.get(
        account_kind, ("平台账号", "相关业务操作")
    )
    enabled, group_ids = get_session_alert_config(db)
    if enabled and group_ids:
        title = "账号登录态失效告警"
        lines = [
            f"**账号名称**：{label}",
            f"**账号类型**：{kind_label}",
            f"**受影响业务**：{impact_desc}",
            f"**异常原因**：{str(error_msg or '登录态已过期')[:240]}",
            "**处理建议**：请前往「系统与配置」点击对应账号的「重新扫码」或重新授权",
        ]
        for gid in group_ids:
            try:
                send_group_text_notification(
                    db,
                    gid,
                    title=title,
                    lines=lines,
                    event_type="session_expired",
                    template="red",
                    event_time=now,
                )
            except Exception:
                pass

    for admin_uid in _get_admin_user_ids(db):
        try:
            create_in_app_notification(
                db,
                category="session_alert",
                level="error",
                title=f"{kind_label}「{label}」登录已失效",
                content=f"受影响业务：{impact_desc}。请前往系统与配置重新扫码续登。",
                brand_id=brand_id,
                user_id=admin_uid,
                target_path="/settings",
                meta={
                    "account_kind": account_kind,
                    "account_id": account_id,
                    "label": label,
                },
            )
        except Exception:
            pass

    if account_kind == "kuaishou_oauth":
        try:
            from app.services.live_monitor import pause_live_rooms_for_expired_oauth_account

            pause_live_rooms_for_expired_oauth_account(
                db, account_id=account_id, label=label
            )
        except Exception:
            pass

    return True


def notify_creators_of_pending_recovery(
    db: Session,
    *,
    account_kind: str,
    account_id: int,
    label: str,
    brand_id: int | None = None,
) -> dict[str, int]:
    """Notify affected business creators in-app when an account recovers."""
    from app.models.packaging import Material, PackagingOrder
    from app.models.visibility import VisibilityLog
    from app.services.notifications import create_in_app_notification

    cutoff = utcnow_naive() - timedelta(days=RECOVERY_LOOKBACK_DAYS)
    notified_users = 0
    pending_items = 0

    if account_kind == "kuaishou_dsp_web":
        mat_stmt = select(Material).where(
            Material.rename_status == "failed",
            Material.updated_at >= cutoff,
        )
        if brand_id is not None:
            mat_stmt = mat_stmt.where(Material.brand_id == brand_id)
        failed_mats = list(db.scalars(mat_stmt).all())
        expired_mats = [
            m for m in failed_mats if is_auth_expired_error_text(m.rename_error)
        ]
        if expired_mats:
            mat_ids = [m.id for m in expired_mats]
            order_rows = db.execute(
                select(PackagingOrder.material_id, PackagingOrder.created_by).where(
                    PackagingOrder.material_id.in_(mat_ids),
                    PackagingOrder.created_by.isnot(None),
                )
            ).all()
            owners_by_mat: dict[int, set[int]] = {}
            for m in expired_mats:
                owners = owners_by_mat.setdefault(m.id, set())
                if m.created_by:
                    owners.add(int(m.created_by))
            for mid, uid in order_rows:
                if uid:
                    owners_by_mat.setdefault(int(mid), set()).add(int(uid))

            mats_by_user: dict[int, set[int]] = {}
            for m in expired_mats:
                for uid in owners_by_mat.get(m.id, set()):
                    mats_by_user.setdefault(uid, set()).add(m.id)

            for uid, user_mat_ids in mats_by_user.items():
                pending_items += len(user_mat_ids)
                notified_users += 1
                create_in_app_notification(
                    db,
                    category="session_recovery_pending",
                    level="warning",
                    title="金牛网页后台已恢复，待确认补打标",
                    content=(
                        f"账号「{label}」已恢复登录，你有 {len(user_mat_ids)} 条素材因登录过期导致打标失败，"
                        "请前往「素材台账」确认是否补跑。"
                    ),
                    brand_id=brand_id,
                    user_id=uid,
                    target_path="/materials",
                    meta={
                        "account_kind": account_kind,
                        "account_id": account_id,
                        "count": len(user_mat_ids),
                    },
                )

    if account_kind in ("creator_account", "kuaishou_dsp_web"):
        log_stmt = select(VisibilityLog).where(
            VisibilityLog.result_status == "failed",
            VisibilityLog.created_at >= cutoff,
            VisibilityLog.operator_id.isnot(None),
        )
        if account_kind == "creator_account":
            log_stmt = log_stmt.where(VisibilityLog.creator_account_id == account_id)
        elif brand_id is not None:
            log_stmt = log_stmt.where(VisibilityLog.brand_id == brand_id)

        failed_logs = list(db.scalars(log_stmt.order_by(VisibilityLog.id.desc())).all())
        expired_logs = [
            lg for lg in failed_logs if is_auth_expired_error_text(lg.error_message)
        ]
        if expired_logs:
            pids = list({lg.photo_id for lg in expired_logs})
            deleted_pids = set(
                db.scalars(
                    select(Material.photo_id).where(
                        Material.photo_id.in_(pids),
                        Material.visibility_status == "deleted",
                    )
                ).all()
            )
            seen_keys: set[tuple[int | None, str, int | None]] = set()
            logs_by_user: dict[int, list[int]] = {}
            for lg in expired_logs:
                if lg.photo_id in deleted_pids:
                    continue
                dedup_key = (lg.creator_account_id, lg.photo_id, lg.operator_id)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                if lg.operator_id:
                    logs_by_user.setdefault(int(lg.operator_id), []).append(lg.id)

            for uid, log_ids in logs_by_user.items():
                pending_items += len(log_ids)
                notified_users += 1
                create_in_app_notification(
                    db,
                    category="session_recovery_pending",
                    level="warning",
                    title="账号登录已恢复，待确认补删视频",
                    content=(
                        f"账号「{label}」已恢复登录，你有 {len(log_ids)} 条视频删除任务因登录过期失败，"
                        "请前往「视频可见性管理」确认是否补跑。"
                    ),
                    brand_id=brand_id,
                    user_id=uid,
                    target_path="/visibility",
                    meta={
                        "account_kind": account_kind,
                        "account_id": account_id,
                        "count": len(log_ids),
                    },
                )

    return {"notified_users": notified_users, "pending_items": pending_items}


def handle_account_recovered(
    db: Session,
    *,
    account_kind: str,
    account_id: int,
    label: str,
    brand_id: int | None = None,
) -> dict[str, int]:
    """Reset alert state, send 1 recovery Feishu notice if alerted, and notify creators."""
    from app.services.feishu import format_shanghai_time, send_group_text_notification
    from app.services.notifications import create_in_app_notification

    state_key = f"{account_kind}:{account_id}"
    state = _load_alert_state(db)
    prev = state.get(state_key) or {}
    was_alerted = prev.get("alerted") is True

    if was_alerted:
        now = utcnow_naive()
        state[state_key] = {
            "alerted": False,
            "recovered_at": now.isoformat(),
            "label": label,
        }
        _save_alert_state(db, state)

        kind_label, _ = _ACCOUNT_KIND_META.get(account_kind, ("平台账号", ""))
        enabled, group_ids = get_session_alert_config(db)
        if enabled and group_ids:
            title = "账号登录态已恢复"
            lines = [
                f"**账号名称**：{label}",
                f"**账号类型**：{kind_label}",
                "**状态说明**：登录凭据已刷新为有效状态，相关业务已可正常执行",
            ]
            for gid in group_ids:
                try:
                    send_group_text_notification(
                        db,
                        gid,
                        title=title,
                        lines=lines,
                        event_type="session_recovered",
                        template="green",
                        event_time=now,
                    )
                except Exception:
                    pass

        for admin_uid in _get_admin_user_ids(db):
            try:
                create_in_app_notification(
                    db,
                    category="session_alert",
                    level="success",
                    title=f"{kind_label}「{label}」已恢复",
                    content="账号登录态已恢复正常。",
                    brand_id=brand_id,
                    user_id=admin_uid,
                    target_path="/settings",
                )
            except Exception:
                pass

    if account_kind == "kuaishou_oauth":
        try:
            from app.jobs.live_job import schedule_live_rooms_auth_recovery_probe
            from app.services.live_monitor import resume_live_rooms_for_recovered_oauth_account

            resumed_ids = resume_live_rooms_for_recovered_oauth_account(
                db,
                account_id=account_id,
                label=label,
                brand_id=brand_id,
            )
            if resumed_ids:
                schedule_live_rooms_auth_recovery_probe(
                    resumed_ids,
                    account_id=account_id,
                    delay_sec=2,
                )
        except Exception:
            pass

    return notify_creators_of_pending_recovery(
        db,
        account_kind=account_kind,
        account_id=account_id,
        label=label,
        brand_id=brand_id,
    )
