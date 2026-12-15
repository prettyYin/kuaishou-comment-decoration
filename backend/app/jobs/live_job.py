from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.core.scheduler import scheduler
from app.database import SessionLocal, get_active
from app.models.live import LiveRoom
from app.services.live_monitor import check_single_room_now, run_live_monitor_cycle

logger = logging.getLogger(__name__)


def run_live_monitor_job() -> None:
    db = SessionLocal()
    try:
        summary = run_live_monitor_cycle(
            db,
            respect_window=True,
            sleep_between_rooms=True,
        )
        logger.debug("Live monitor cycle finished: %s", summary)
    except Exception:
        db.rollback()
        logger.exception("Live monitor job failed")
    finally:
        db.close()


def run_live_room_recheck_job(room_id: int) -> None:
    db = SessionLocal()
    try:
        room = get_active(db, LiveRoom, room_id)
        if room is None or not room.is_monitoring or (room.pending_count or 0) <= 0:
            return
        check_single_room_now(db, room)
    except Exception:
        db.rollback()
        logger.exception("Live room fast recheck failed for room_id=%s", room_id)
    finally:
        db.close()


def schedule_live_room_recheck(room_id: int, delay_sec: int) -> bool:
    if not scheduler.running:
        return False
    delay = max(5, int(delay_sec))
    run_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    scheduler.add_job(
        run_live_room_recheck_job,
        trigger="date",
        run_date=run_at,
        args=[room_id],
        id=f"live_recheck_room_{room_id}",
        name=f"直播间 #{room_id} 防抖快速复核",
        replace_existing=True,
        misfire_grace_time=30,
    )
    return True
