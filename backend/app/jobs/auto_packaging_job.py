from __future__ import annotations

import logging

import app.database as database_module
from app.services.auto_packaging import run_due_auto_packaging_rules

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
