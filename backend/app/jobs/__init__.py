from __future__ import annotations

import logging

from apscheduler.schedulers.base import BaseScheduler
from sqlalchemy import select

from app.config import settings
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

logger = logging.getLogger(__name__)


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
    disabled_jobs = settings.scheduler_disabled_job_set

    def _register(job_id: str, func, **kwargs) -> None:
        if job_id in disabled_jobs:
            logger.info("Skipping disabled scheduler job: %s", job_id)
            return
        scheduler.add_job(
            func,
            id=job_id,
            max_instances=1,
            coalesce=True,
            replace_existing=True,
            **kwargs,
        )

    _register(
        "live_monitor_job",
        run_live_monitor_job,
        trigger="interval",
        seconds=live_interval,
        name="快手直播间监控轮询",
    )
    _register(
        "yunyeka_order_poll_job",
        run_order_poll_job,
        trigger="interval",
        seconds=60,
        name="包装订单进度追踪",
    )
    _register(
        "kuaishou_token_refresh_job",
        run_kuaishou_token_refresh_job,
        trigger="interval",
        minutes=30,
        name="磁力引擎授权 Token 自动续期",
    )
    _register(
        "auto_packaging_tick_job",
        run_auto_packaging_job,
        trigger="interval",
        seconds=60,
        name="自动化包装规则定时扫描",
    )
    _register(
        "auto_packaging_queue_job",
        run_auto_packaging_queue_job,
        trigger="interval",
        seconds=120,
        name="自动化包装队列串行消费与余额恢复续单",
    )
    _register(
        "comment_reply_poll_job",
        run_comment_reply_poll_job,
        trigger="interval",
        seconds=60,
        name="评论订单自动回复轮询",
    )
    _register(
        "account_session_keepalive_job",
        run_session_keepalive_job,
        trigger="interval",
        hours=12,
        name="账号登录态12小时保活与巡检",
    )
