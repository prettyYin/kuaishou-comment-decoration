from __future__ import annotations

import logging

from sqlalchemy import select

from app.database import SessionLocal
from app.models.base import utcnow_naive
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.models.visibility import CreatorAccount
from app.services.creator_visibility import check_creator_account_liveness
from app.services.credential_pool import test_pool_item
from app.services.session_guard import handle_account_expired

logger = logging.getLogger(__name__)


def run_session_keepalive_job() -> None:
    """12-hour keepalive & liveness probe for creator, DSP web, and OAuth accounts."""
    db = SessionLocal()
    try:
        from sqlalchemy import or_
        from app.core.rbac import get_demo_brand_ids

        demo_ids = get_demo_brand_ids(db)
        creator_stmt = select(CreatorAccount)
        if demo_ids:
            creator_stmt = creator_stmt.where(
                or_(CreatorAccount.brand_id.is_(None), CreatorAccount.brand_id.notin_(demo_ids))
            )
        creator_accounts = list(db.scalars(creator_stmt).all())
        for acc in creator_accounts:
            try:
                check_creator_account_liveness(db, acc, notify_on_change=True)
            except Exception as exc:
                logger.warning("CreatorAccount(%s) keepalive error: %s", acc.id, exc)

        dsp_items = list(
            db.scalars(
                select(CredentialPoolItem).where(
                    CredentialPoolItem.provider == "kuaishou_dsp_web",
                    CredentialPoolItem.is_active.is_(True),
                )
            ).all()
        )
        for item in dsp_items:
            try:
                test_pool_item(db, item, notify_on_change=True)
            except Exception as exc:
                logger.warning("CredentialPoolItem(%s) keepalive error: %s", item.id, exc)

        now = utcnow_naive()
        oauth_accounts = list(db.scalars(select(KuaishouOAuthAccount)).all())
        for oacc in oauth_accounts:
            try:
                if oacc.status == "expired" or (
                    oacc.refresh_token_expires_at is not None
                    and oacc.refresh_token_expires_at <= now
                ):
                    if oacc.status != "expired":
                        oacc.status = "expired"
                        oacc.last_error = "refresh_token 已过期，请重新使用 auth_code 授权"
                        db.commit()
                    handle_account_expired(
                        db,
                        account_kind="kuaishou_oauth",
                        account_id=oacc.id,
                        label=oacc.account_name,
                        error_msg=oacc.last_error or "快手开放平台授权已失效",
                        brand_id=oacc.brand_id,
                    )
            except Exception as exc:
                logger.warning("KuaishouOAuthAccount(%s) keepalive error: %s", oacc.id, exc)
    finally:
        db.close()
