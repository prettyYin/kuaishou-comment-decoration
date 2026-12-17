from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.core.scheduler import scheduler
from app.database import SessionLocal, get_active
from app.models.live import LiveRoom
from app.services.live_monitor import (
    apply_probe_result,
    check_single_room_now,
    probe_dsp_authorized_batch,
    run_live_monitor_cycle,
)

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


def run_live_rooms_auth_recovery_probe_job(room_ids: list[int]) -> None:
    if not room_ids:
        return
    db = SessionLocal()
    try:
        rooms = list(
            db.query(LiveRoom)
            .filter(
                LiveRoom.id.in_(room_ids),
                LiveRoom.deleted_at.is_(None),
                LiveRoom.is_monitoring.is_(True),
                LiveRoom.source_type == "dsp_authorized",
            )
            .all()
        )
        if not rooms:
            return
        dsp_results = probe_dsp_authorized_batch(db, rooms)
        for r in rooms:
            probe_result, source_used, detail = dsp_results.get(
                r.id, ("check_error", "dsp_authorized", {"error": "Missing DSP result"})
            )
            apply_probe_result(
                db,
                r,
                probe_result,
                source_used=source_used,
                detail=detail,
                error_detail=detail.get("error") if isinstance(detail, dict) else None,
            )
    except Exception:
        db.rollback()
        logger.exception("Live rooms auth recovery probe failed for room_ids=%s", room_ids)
    finally:
        db.close()


def schedule_live_rooms_auth_recovery_probe(
    room_ids: list[int],
    *,
    account_id: int | None = None,
    delay_sec: int = 2,
) -> bool:
    if not room_ids or not scheduler.running:
        return False
    delay = max(1, int(delay_sec))
    run_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    job_id = (
        f"live_auth_recovery_acc_{account_id}"
        if account_id is not None
        else f"live_auth_recovery_{min(room_ids)}"
    )
    scheduler.add_job(
        run_live_rooms_auth_recovery_probe_job,
        trigger="date",
        run_date=run_at,
        args=[list(dict.fromkeys(room_ids))],
        id=job_id,
        name=f"授权恢复后直播间批量复核 ({len(room_ids)} 间)",
        replace_existing=True,
        misfire_grace_time=60,
    )
    return True
