from __future__ import annotations

import logging

import app.database as database_module
from app.services.auto_packaging import (
    check_and_resume_paused_queue,
    process_auto_packaging_queue,
    run_due_auto_packaging_rules,
)

logger = logging.getLogger(__name__)


def run_auto_packaging_job() -> None:
    db = database_module.SessionLocal()
    try:
        summary = run_due_auto_packaging_rules(db)
        logger.debug("Auto packaging tick finished: %s", summary)
    except Exception:
        db.rollback()
        logger.exception("Auto packaging job failed")
    finally:
        db.close()


def run_auto_packaging_queue_job() -> None:
    db = database_module.SessionLocal()
    try:
        resumed = check_and_resume_paused_queue(db, trigger_worker=False)
        q_summary = process_auto_packaging_queue(db)
        logger.debug(
            "Auto packaging queue job finished: resumed=%s processed=%s",
            resumed,
            q_summary,
        )
    except Exception:
        db.rollback()
        logger.exception("Auto packaging queue job failed")
    finally:
        db.close()
