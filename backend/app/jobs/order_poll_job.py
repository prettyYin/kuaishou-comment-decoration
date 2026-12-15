from __future__ import annotations

import logging

from app.database import SessionLocal
from app.services.packaging import sync_yunyeka_orders

logger = logging.getLogger(__name__)


def run_order_poll_job() -> None:
    db = SessionLocal()
    try:
        summary = sync_yunyeka_orders(db)
        logger.debug("Yunyeka order poll cycle finished: %s", summary)
    except Exception:
        db.rollback()
        logger.exception("Yunyeka order poll job failed")
    finally:
        db.close()
