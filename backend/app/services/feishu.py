from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.crypto import decrypt_str
from app.models.base import utcnow_naive
from app.models.live import FeishuNotificationGroup, FeishuSendLog, FeishuWebhook

logger = logging.getLogger(__name__)

SHANGHAI_TZ = timezone(timedelta(hours=8))


def compute_feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(
        string_to_sign.encode("utf-8"),
        b"",
        digestmod=hashlib.sha256,
    ).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def format_duration_cn(seconds: int | None) -> str:
    if seconds is None:
        return "未知"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours > 0:
        parts.append(f"{hours}小时")
    if minutes > 0 or hours > 0:
        parts.append(f"{minutes}分")
    parts.append(f"{secs}秒")
    return "".join(parts)


def format_shanghai_time(dt: datetime | None) -> str:
    if dt is None:
        dt = utcnow_naive()
    aware_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return aware_utc.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")


def build_unified_feishu_card_payload(
    *,
    title: str,
    template: str = "blue",
    lines: list[str],
    action_button: tuple[str, str] | None = None,
    event_time: datetime | None = None,
    footer_prefix: str = "红脉工坊",
    secret: str | None = None,
) -> dict[str, Any]:
    """Build a unified Feishu interactive card payload without any @ mentions."""
    body_md = "\n".join(lines) if lines else title
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": body_md},
        }
    ]
    if action_button is not None and action_button[0].strip() and action_button[1].strip():
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": action_button[0].strip()},
                        "type": "primary",
                        "url": action_button[1].strip(),
                    }
                ],
            }
        )
    elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": f"{footer_prefix} · {format_shanghai_time(event_time)}",
                }
            ],
        }
    )

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
            },
            "elements": elements,
        },
    }

    if secret and secret.strip():
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = compute_feishu_sign(ts, secret.strip())

    return payload


def build_live_card_payload(
    event_type: str,
    *,
    anchor_name: str,
    account_id: str,
    event_time: datetime | None,
    duration_seconds: int | None,
    live_url: str,
    secret: str | None = None,
) -> dict[str, Any]:
    """Build Feishu interactive card payload for live room notifications."""
    if event_type == "live_start":
        title = f"开播提醒 · {anchor_name}"
        template = "green"
        status_label = "开播"
        time_label = "开播时间"
    elif event_type == "live_end":
        title = f"下播提醒 · {anchor_name}"
        template = "orange"
        status_label = "下播"
        time_label = "下播时间"
    else:
        title = "通知测试"
        template = "blue"
        status_label = "测试推送"
        time_label = "测试时间"

    formatted_time = format_shanghai_time(event_time)
    formatted_duration = format_duration_cn(duration_seconds)

    lines = [
        f"**主播名称**：{anchor_name}",
        f"**账号 ID**：{account_id}",
        f"**状态**：{status_label}",
        f"**{time_label}**：{formatted_time}",
        f"**本场已播时长**：{formatted_duration}",
        f"**直播间直达链接**：[{live_url}]({live_url})" if live_url else "**直播间直达链接**：暂无",
    ]

    return build_unified_feishu_card_payload(
        title=title,
        template=template,
        lines=lines,
        action_button=("直达直播间", live_url) if live_url else None,
        event_time=event_time,
        secret=secret,
    )


def send_to_webhook(
    db: Session,
    webhook: FeishuWebhook,
    card_builder_kwargs: dict[str, Any],
    *,
    room_id: int | None = None,
    event_type: str = "live_end",
    http_client: httpx.Client | None = None,
) -> tuple[bool, str]:
    webhook_url = decrypt_str(webhook.webhook_url_encrypted)
    secret = decrypt_str(webhook.secret_encrypted) if webhook.secret_encrypted else None

    payload = build_live_card_payload(
        event_type,
        anchor_name=str(card_builder_kwargs.get("anchor_name") or ""),
        account_id=str(card_builder_kwargs.get("account_id") or ""),
        event_time=card_builder_kwargs.get("event_time"),
        duration_seconds=card_builder_kwargs.get("duration_seconds"),
        live_url=str(card_builder_kwargs.get("live_url") or ""),
        secret=secret,
    )

    own_client = http_client is None
    client: httpx.Client | None = None
    success = False
    response_text = ""
    if not settings.FEISHU_PUSH_ENABLED:
        logger.info(
            "[FEISHU_DRY_RUN] FEISHU_PUSH_ENABLED=false, skipped Feishu push (group_id=%s, webhook_id=%s, event_type=%s)",
            webhook.group_id,
            webhook.id,
            event_type,
        )
        success = True
        response_text = "[DRY_RUN] FEISHU_PUSH_ENABLED=false，已拦截真实推送"
    else:
        client = http_client or httpx.Client(timeout=15.0)
        try:
            resp = client.post(webhook_url, json=payload)
            response_text = resp.text[:2000]
            if resp.status_code < 400:
                try:
                    body = resp.json()
                    code = body.get("code")
                    status_code = body.get("StatusCode")
                    if code == 0 or status_code == 0 or (code is None and status_code is None):
                        success = True
                except Exception:
                    success = True
        except Exception as exc:
            response_text = str(exc)[:2000]
            success = False
        finally:
            if own_client and client is not None:
                client.close()

    # Redact sign before persisting send log
    log_payload = dict(payload)
    if "sign" in log_payload:
        log_payload["sign"] = "***REDACTED***"

    log_entry = FeishuSendLog(
        group_id=webhook.group_id,
        webhook_id=webhook.id,
        room_id=room_id,
        event_type=event_type,
        payload=log_payload,
        success=success,
        response_text=response_text,
    )
    db.add(log_entry)
    db.commit()
    return success, response_text


def _infer_feishu_card_template(title: str) -> str:
    if any(kw in title for kw in ("告警", "失效", "熔断", "异常", "失败", "不足")):
        return "red"
    if any(kw in title for kw in ("已恢复", "恢复", "成功")):
        return "green"
    if any(kw in title for kw in ("暂停", "下播", "提醒")):
        return "orange"
    return "blue"


def send_group_text_notification(
    db: Session,
    group_id: int | None,
    *,
    title: str,
    lines: list[str],
    event_type: str = "auto_packaging",
    template: str | None = None,
    action_button: tuple[str, str] | None = None,
    event_time: datetime | None = None,
    http_client: httpx.Client | None = None,
) -> list[tuple[int, bool, str]]:
    """Send a unified Feishu interactive card summary to all active webhooks in a group."""
    if group_id is None:
        return []
    group = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == group_id)
    )
    if group is None or not group.is_active:
        return []

    results: list[tuple[int, bool, str]] = []
    resolved_template = template or _infer_feishu_card_template(title)

    for webhook in group.webhooks:
        if not webhook.is_active:
            continue
        webhook_url = decrypt_str(webhook.webhook_url_encrypted)
        secret = decrypt_str(webhook.secret_encrypted) if webhook.secret_encrypted else None
        payload = build_unified_feishu_card_payload(
            title=title,
            template=resolved_template,
            lines=lines,
            action_button=action_button,
            event_time=event_time,
            secret=secret,
        )

        own_client = http_client is None
        client: httpx.Client | None = None
        success = False
        response_text = ""
        if not settings.FEISHU_PUSH_ENABLED:
            logger.info(
                "[FEISHU_DRY_RUN] FEISHU_PUSH_ENABLED=false, skipped Feishu group text push (group_id=%s, webhook_id=%s, event_type=%s)",
                webhook.group_id,
                webhook.id,
                event_type,
            )
            success = True
            response_text = "[DRY_RUN] FEISHU_PUSH_ENABLED=false，已拦截真实推送"
        else:
            client = http_client or httpx.Client(timeout=15.0)
            try:
                resp = client.post(webhook_url, json=payload)
                response_text = resp.text[:2000]
                if resp.status_code < 400:
                    try:
                        body = resp.json()
                        code = body.get("code")
                        status_code = body.get("StatusCode")
                        if code == 0 or status_code == 0 or (code is None and status_code is None):
                            success = True
                    except Exception:
                        success = True
            except Exception as exc:
                response_text = str(exc)[:2000]
                success = False
            finally:
                if own_client and client is not None:
                    client.close()

        log_payload = dict(payload)
        if "sign" in log_payload:
            log_payload["sign"] = "***REDACTED***"
        db.add(
            FeishuSendLog(
                group_id=webhook.group_id,
                webhook_id=webhook.id,
                room_id=None,
                event_type=event_type,
                payload=log_payload,
                success=success,
                response_text=response_text,
            )
        )
        db.commit()
        results.append((webhook.id, success, response_text))

    return results


def send_group_notification(
    db: Session,
    group_id: int | None,
    *,
    room_id: int,
    event_type: str,
    anchor_name: str,
    account_id: str,
    event_time: datetime | None,
    duration_seconds: int | None,
    live_url: str,
    http_client: httpx.Client | None = None,
) -> list[tuple[int, bool, str]]:
    if group_id is None:
        return []
    group = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == group_id)
    )
    if group is None or not group.is_active:
        return []

    results: list[tuple[int, bool, str]] = []
    for webhook in group.webhooks:
        if not webhook.is_active:
            continue
        ok, resp_text = send_to_webhook(
            db,
            webhook,
            {
                "anchor_name": anchor_name,
                "account_id": account_id,
                "event_time": event_time,
                "duration_seconds": duration_seconds,
                "live_url": live_url,
            },
            room_id=room_id,
            event_type=event_type,
            http_client=http_client,
        )
        results.append((webhook.id, ok, resp_text))
    return results


def test_single_webhook(
    db: Session,
    webhook: FeishuWebhook,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[bool, str]:
    now = utcnow_naive()
    ok, resp_text = send_to_webhook(
        db,
        webhook,
        {
            "anchor_name": "红脉工坊测试直播间",
            "account_id": "test_demo_001",
            "event_time": now,
            "duration_seconds": 3661,
            "live_url": "https://live.kuaishou.com/",
        },
        room_id=None,
        event_type="test",
        http_client=http_client,
    )
    webhook.last_test_at = utcnow_naive()
    webhook.last_test_status = "success" if ok else "failed"
    db.commit()
    db.refresh(webhook)
    return ok, resp_text
