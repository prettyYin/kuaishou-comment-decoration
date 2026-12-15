from __future__ import annotations

import logging

import app.database as database_module
from app.services.kuaishou_comment_reply import run_due_comment_reply_tasks

logger = logging.getLogger(__name__)


def run_comment_reply_poll_job() -> None:
    db = database_module.SessionLocal()
    try:
        summary = run_due_comment_reply_tasks(db)
        logger.debug("Comment reply poll tick finished: %s", summary)
    except Exception:
        db.rollback()
        logger.exception("Comment reply poll job failed")
    finally:
        db.close()
