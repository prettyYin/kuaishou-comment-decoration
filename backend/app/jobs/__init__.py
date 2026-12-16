from __future__ import annotations

from apscheduler.schedulers.base import BaseScheduler
from sqlalchemy import select

from app.database import SessionLocal
from app.jobs.auto_packaging_job import (
    run_auto_packaging_job,
    run_auto_packaging_queue_job,
)
from app.jobs.comment_reply_job import run_comment_reply_poll_job
from app.jobs.live_job import run_live_monitor_job
from app.jobs.order_poll_job import run_order_poll_job
from app.jobs.session_keepalive_job import run_session_keepalive_job
from app.models.system import SystemConfig
from app.services.kuaishou_oauth import auto_refresh_expiring_accounts


def run_kuaishou_token_refresh_job() -> None:
    db = SessionLocal()
    try:
        auto_refresh_expiring_accounts(db, threshold_minutes=120)
    except Exception:
        pass
    finally:
        db.close()


def _load_interval(key: str, default_sec: int, minimum: int = 5) -> int:
    db = SessionLocal()
    try:
        cfg = db.scalar(select(SystemConfig).where(SystemConfig.key == key))
        if cfg is not None and cfg.value is not None:
            return max(minimum, int(cfg.value))
    except Exception:
        pass
    finally:
        db.close()
    return default_sec


def register_jobs(scheduler: BaseScheduler) -> None:
    live_interval = _load_interval("live_monitor_default_interval_sec", 120, minimum=10)

    scheduler.add_job(
        run_live_monitor_job,
        trigger="interval",
        seconds=live_interval,
        id="live_monitor_job",
        name="快手直播间监控轮询",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_order_poll_job,
        trigger="interval",
        seconds=60,
        id="yunyeka_order_poll_job",
        name="包装订单进度追踪",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_kuaishou_token_refresh_job,
        trigger="interval",
        minutes=30,
        id="kuaishou_token_refresh_job",
        name="磁力引擎授权 Token 自动续期",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_auto_packaging_job,
        trigger="interval",
        seconds=60,
        id="auto_packaging_tick_job",
        name="自动化包装规则定时扫描",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_auto_packaging_queue_job,
        trigger="interval",
        seconds=120,
        id="auto_packaging_queue_job",
        name="自动化包装队列串行消费与余额恢复续单",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_comment_reply_poll_job,
        trigger="interval",
        seconds=60,
        id="comment_reply_poll_job",
        name="评论订单自动回复轮询",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        run_session_keepalive_job,
        trigger="interval",
        hours=12,
        id="account_session_keepalive_job",
        name="账号登录态12小时保活与巡检",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
