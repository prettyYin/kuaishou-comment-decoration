from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    assert_brand_access,
    get_db,
    is_super_admin,
    require_any_permission,
    require_permissions,
    resolve_list_brand_filter,
    resolve_target_brand_id,
)
from app.core.rbac import can_view_all_visibility_logs, user_has_permissions
from app.models.auth import User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.packaging import Material
from app.models.visibility import CreatorAccount, VisibilityLog
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.visibility import (
    ConfirmDeleteRecoveryRequest,
    ConfirmDeleteRecoveryResponse,
    CreatorAccountCreateRequest,
    CreatorAccountOut,
    CreatorAccountUpdateRequest,
    PendingDeleteRecoveryItem,
    PendingDeleteRecoveryResponse,
    QrSessionCreateRequest,
    QrSessionCreateResponse,
    QrSessionPollResponse,
    VisibilityBatchDeleteItemResult,
    VisibilityBatchDeleteRequest,
    VisibilityBatchDeleteResponse,
    VisibilityDeletePreviewRequest,
    VisibilityDeletePreviewResponse,
    VisibilityEspVideoListResponse,
    VisibilityLogOut,
)
from app.services import kuaishou_rename
from app.services.creator_visibility import (
    batch_sync_and_delete,
    bind_creator_account_by_cookies,
    check_creator_account_liveness,
    poll_qr_session,
    preview_batch_delete,
    serialize_creator_account,
    start_qr_session,
    update_creator_account,
)
from app.services.session_guard import (
    RECOVERY_DISMISSED_TAG,
    RECOVERY_DONE_TAG,
    RECOVERY_LOOKBACK_DAYS,
    is_auth_expired_error_text,
)

router = APIRouter(prefix="/visibility", tags=["visibility"])


@router.get("/accounts", response_model=list[CreatorAccountOut])
def list_creator_accounts(
    brand_id: int | None = Query(default=None),
    current_user: User = Depends(require_any_permission("visibility:read", "sys_creator:read")),
    db: Session = Depends(get_db),
) -> list[CreatorAccountOut]:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    stmt = select(CreatorAccount)
    if allowed_brand_ids is not None:
        stmt = stmt.where(CreatorAccount.brand_id.in_(allowed_brand_ids))
    rows = db.scalars(stmt.order_by(CreatorAccount.id.desc())).all()
    return [CreatorAccountOut.model_validate(serialize_creator_account(a)) for a in rows]


@router.post(
    "/accounts",
    response_model=CreatorAccountOut,
    status_code=status.HTTP_201_CREATED,
)
def create_creator_account(
    body: CreatorAccountCreateRequest,
    current_user: User = Depends(require_permissions("sys_creator:create")),
    db: Session = Depends(get_db),
) -> CreatorAccountOut:
    target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    try:
        acc = bind_creator_account_by_cookies(
            db,
            label=body.label,
            raw_cookies=body.cookies,
            created_by=current_user.id,
            brand_id=target_brand_id,
            oauth_account_id=body.oauth_account_id,
            advertiser_id=body.advertiser_id,
        )
        return CreatorAccountOut.model_validate(serialize_creator_account(acc))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.put("/accounts/{account_id}", response_model=CreatorAccountOut)
def edit_creator_account(
    account_id: int,
    body: CreatorAccountUpdateRequest,
    current_user: User = Depends(require_permissions("sys_creator:update")),
    db: Session = Depends(get_db),
) -> CreatorAccountOut:
    acc = db.scalar(select(CreatorAccount).where(CreatorAccount.id == account_id))
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="创作者账号不存在"
        )
    assert_brand_access(current_user, acc.brand_id)
    target_brand_id = (
        resolve_target_brand_id(db, current_user, body.brand_id)
        if body.brand_id is not None
        else acc.brand_id
    )
    fields_set = body.model_fields_set
    update_oauth = "oauth_account_id" in fields_set or "advertiser_id" in fields_set
    try:
        updated = update_creator_account(
            db,
            acc,
            label=body.label,
            raw_cookies=body.cookies,
            brand_id=target_brand_id,
            oauth_account_id=body.oauth_account_id,
            advertiser_id=body.advertiser_id,
            update_oauth=update_oauth,
            updated_by=current_user.id,
        )
        return CreatorAccountOut.model_validate(serialize_creator_account(updated))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.delete("/accounts/{account_id}", response_model=MessageResponse)
def delete_creator_account(
    account_id: int,
    current_user: User = Depends(require_permissions("sys_creator:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    acc = db.scalar(select(CreatorAccount).where(CreatorAccount.id == account_id))
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="创作者账号不存在"
        )
    assert_brand_access(current_user, acc.brand_id)
    mark_soft_deleted(acc, current_user.id)
    db.commit()
    return MessageResponse(message="已移除创作者账号")


@router.post("/accounts/{account_id}/check", response_model=CreatorAccountOut)
def check_creator_account(
    account_id: int,
    current_user: User = Depends(require_permissions("sys_creator:update")),
    db: Session = Depends(get_db),
) -> CreatorAccountOut:
    acc = db.scalar(select(CreatorAccount).where(CreatorAccount.id == account_id))
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="创作者账号不存在"
        )
    assert_brand_access(current_user, acc.brand_id)
    acc.updated_by = current_user.id
    updated = check_creator_account_liveness(db, acc)
    return CreatorAccountOut.model_validate(serialize_creator_account(updated))


@router.post("/accounts/qr-session", response_model=QrSessionCreateResponse)
def create_qr_login_session(
    body: QrSessionCreateRequest,
    current_user: User = Depends(require_any_permission("sys_creator:create", "sys_creator:relogin")),
    db: Session = Depends(get_db),
) -> QrSessionCreateResponse:
    target_account_id = body.target_account_id
    required_perm = "sys_creator:relogin" if target_account_id is not None else "sys_creator:create"
    if not user_has_permissions(current_user, (required_perm,)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required permission: {required_perm}",
        )
    target_brand_id: int | None
    label = body.label
    oauth_account_id = body.oauth_account_id
    advertiser_id = body.advertiser_id
    if target_account_id is not None:
        existing_acc = db.scalar(
            select(CreatorAccount).where(CreatorAccount.id == target_account_id)
        )
        if existing_acc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="创作者账号不存在"
            )
        assert_brand_access(current_user, existing_acc.brand_id)
        target_brand_id = existing_acc.brand_id
        label = existing_acc.label
        oauth_account_id = existing_acc.oauth_account_id
        advertiser_id = existing_acc.advertiser_id
    else:
        target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    try:
        res = start_qr_session(
            label=label,
            created_by=current_user.id,
            brand_id=target_brand_id,
            oauth_account_id=oauth_account_id,
            advertiser_id=advertiser_id,
            target_account_id=target_account_id,
        )
        return QrSessionCreateResponse(**res)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"启动扫码登录会话失败: {exc}",
        ) from exc


@router.get("/accounts/qr-session/{session_id}", response_model=QrSessionPollResponse)
def get_qr_login_session(
    session_id: str,
    current_user: User = Depends(require_any_permission("sys_creator:create", "sys_creator:relogin")),
    db: Session = Depends(get_db),
) -> QrSessionPollResponse:
    try:
        res = poll_qr_session(db, session_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc

    assert_brand_access(current_user, res.get("brand_id"))
    acc = (
        CreatorAccountOut.model_validate(serialize_creator_account(res["account"]))
        if res.get("account") is not None
        else None
    )
    return QrSessionPollResponse(
        session_id=res["session_id"],
        status=res["status"],
        message=res.get("message"),
        account=acc,
    )


@router.get("/esp-videos", response_model=VisibilityEspVideoListResponse)
def list_visibility_esp_videos(
    creator_account_id: int = Query(...),
    photo_source: str | None = Query(default=None),
    query_value: str | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=90),
    page_num: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(require_permissions("visibility:read")),
    db: Session = Depends(get_db),
) -> VisibilityEspVideoListResponse:
    acc = db.scalar(select(CreatorAccount).where(CreatorAccount.id == creator_account_id))
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="创作者账号不存在"
        )
    assert_brand_access(current_user, acc.brand_id)

    if acc.oauth_account_id is None and not acc.advertiser_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该创作者账号尚未绑定磁力金牛账户，请先点击「编辑」关联磁力金牛账户",
        )

    cleaned_source = (photo_source or "").strip()
    sources = [cleaned_source] if cleaned_source in ("0", "10") else ["0", "10"]

    try:
        res = kuaishou_rename.browse_esp_video_library(
            db,
            oauth_account_id=acc.oauth_account_id,
            advertiser_id=acc.advertiser_id,
            brand_id=acc.brand_id,
            query_value=query_value,
            photo_sources=sources,
            days=days,
            page_num=page_num,
            page_size=page_size,
        )
        return VisibilityEspVideoListResponse(**res)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.post("/preview", response_model=VisibilityDeletePreviewResponse)
def preview_visibility_delete(
    body: VisibilityDeletePreviewRequest,
    current_user: User = Depends(require_permissions("visibility:delete")),
    db: Session = Depends(get_db),
) -> VisibilityDeletePreviewResponse:
    try:
        res = preview_batch_delete(
            db,
            creator_account_id=body.creator_account_id,
            photo_ids=body.photo_ids,
            current_user=current_user,
        )
        return VisibilityDeletePreviewResponse(**res)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.post("/batch-delete", response_model=VisibilityBatchDeleteResponse)
def batch_delete_videos(
    body: VisibilityBatchDeleteRequest,
    current_user: User = Depends(require_permissions("visibility:delete")),
    db: Session = Depends(get_db),
) -> VisibilityBatchDeleteResponse:
    try:
        res = batch_sync_and_delete(
            db,
            creator_account_id=body.creator_account_id,
            photo_ids=body.photo_ids,
            confirm_count=body.confirm_count,
            operator_id=current_user.id,
            current_user=current_user,
        )
        return VisibilityBatchDeleteResponse(**res)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.get("/logs", response_model=PaginatedResponse[VisibilityLogOut])
def list_visibility_logs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    photo_id: str | None = Query(default=None),
    brand_id: int | None = Query(default=None),
    creator_account_id: int | None = Query(default=None),
    action: str | None = Query(default=None),
    result_status: str | None = Query(default=None),
    current_user: User = Depends(require_permissions("visibility:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[VisibilityLogOut]:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    stmt = select(VisibilityLog)
    count_stmt = select(func.count(VisibilityLog.id))
    if not can_view_all_visibility_logs(current_user):
        owner_filter = func.coalesce(VisibilityLog.created_by, VisibilityLog.operator_id) == current_user.id
        stmt = stmt.where(owner_filter)
        count_stmt = count_stmt.where(owner_filter)
    if allowed_brand_ids is not None:
        stmt = stmt.where(VisibilityLog.brand_id.in_(allowed_brand_ids))
        count_stmt = count_stmt.where(VisibilityLog.brand_id.in_(allowed_brand_ids))
    if photo_id:
        stmt = stmt.where(VisibilityLog.photo_id == photo_id.strip())
        count_stmt = count_stmt.where(VisibilityLog.photo_id == photo_id.strip())
    if creator_account_id is not None:
        stmt = stmt.where(VisibilityLog.creator_account_id == creator_account_id)
        count_stmt = count_stmt.where(VisibilityLog.creator_account_id == creator_account_id)
    if action:
        stmt = stmt.where(VisibilityLog.action == action.strip())
        count_stmt = count_stmt.where(VisibilityLog.action == action.strip())
    if result_status:
        stmt = stmt.where(VisibilityLog.result_status == result_status.strip())
        count_stmt = count_stmt.where(VisibilityLog.result_status == result_status.strip())

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(VisibilityLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    actor_ids = {
        uid
        for r in rows
        for uid in (r.created_by, r.operator_id)
        if uid is not None
    }
    user_map: dict[int, str] = {}
    if actor_ids:
        actors = db.scalars(
            select(User)
            .execution_options(include_deleted=True)
            .where(User.id.in_(actor_ids))
        ).all()
        user_map = {u.id: (u.display_name or u.username) for u in actors}
    items: list[VisibilityLogOut] = []
    for r in rows:
        out = VisibilityLogOut.model_validate(r)
        actor_id = r.created_by if r.created_by is not None else r.operator_id
        out.operator_name = user_map.get(actor_id) if actor_id is not None else None
        items.append(out)
    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/pending-delete-recovery", response_model=PendingDeleteRecoveryResponse)
def list_pending_delete_recovery(
    current_user: User = Depends(require_permissions("visibility:recover_delete")),
    db: Session = Depends(get_db),
) -> PendingDeleteRecoveryResponse:
    cutoff = utcnow_naive() - timedelta(days=RECOVERY_LOOKBACK_DAYS)
    logs = list(
        db.scalars(
            select(VisibilityLog)
            .where(
                VisibilityLog.result_status == "failed",
                VisibilityLog.created_at >= cutoff,
                VisibilityLog.operator_id == current_user.id,
                VisibilityLog.creator_account_id.isnot(None),
            )
            .order_by(VisibilityLog.id.desc())
        ).all()
    )
    expired_logs = [lg for lg in logs if is_auth_expired_error_text(lg.error_message)]
    if not expired_logs:
        return PendingDeleteRecoveryResponse(total=0, items=[])

    pids = list({lg.photo_id for lg in expired_logs})
    deleted_pids = set(
        db.scalars(
            select(Material.photo_id).where(
                Material.photo_id.in_(pids),
                Material.visibility_status == "deleted",
            )
        ).all()
    )

    acc_ids = list({int(lg.creator_account_id) for lg in expired_logs if lg.creator_account_id})
    acc_map = {
        a.id: a
        for a in db.scalars(select(CreatorAccount).where(CreatorAccount.id.in_(acc_ids))).all()
    }

    seen: set[tuple[int, str]] = set()
    items: list[PendingDeleteRecoveryItem] = []
    for lg in expired_logs:
        if lg.photo_id in deleted_pids or not lg.creator_account_id:
            continue
        acc = acc_map.get(int(lg.creator_account_id))
        if acc is None:
            continue
        key = (acc.id, lg.photo_id)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            PendingDeleteRecoveryItem(
                log_id=lg.id,
                photo_id=lg.photo_id,
                creator_account_id=acc.id,
                creator_account_label=acc.label,
                account_active=(acc.status == "active"),
                action=lg.action,
                error_message=lg.error_message,
                created_at=lg.created_at,
            )
        )
    return PendingDeleteRecoveryResponse(total=len(items), items=items)


@router.post("/confirm-delete-recovery", response_model=ConfirmDeleteRecoveryResponse)
def confirm_delete_recovery(
    body: ConfirmDeleteRecoveryRequest,
    current_user: User = Depends(require_permissions("visibility:recover_delete")),
    db: Session = Depends(get_db),
) -> ConfirmDeleteRecoveryResponse:
    unique_log_ids = list(dict.fromkeys(int(lid) for lid in body.log_ids))
    logs = list(
        db.scalars(select(VisibilityLog).where(VisibilityLog.id.in_(unique_log_ids))).all()
    )
    if not logs:
        return ConfirmDeleteRecoveryResponse(
            total=0, success_count=0, failed_count=0, results=[]
        )

    is_admin = is_super_admin(current_user) or any(
        r.code == "admin" for r in (current_user.roles or [])
    )
    authorized_logs = [
        lg
        for lg in logs
        if is_admin or lg.operator_id == current_user.id
    ]
    if not authorized_logs:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="仅可由任务创建者本人确认补跑",
        )

    if body.dismiss:
        results: list[VisibilityBatchDeleteItemResult] = []
        for lg in authorized_logs:
            old_err = str(lg.error_message or "").strip()
            if not old_err.startswith(RECOVERY_DISMISSED_TAG):
                lg.error_message = f"{RECOVERY_DISMISSED_TAG} {old_err}"[:2000]
            lg.updated_by = current_user.id
            lg.updated_at = utcnow_naive()
            results.append(
                VisibilityBatchDeleteItemResult(
                    photo_id=lg.photo_id,
                    action=lg.action,
                    result_status="skipped",
                    visibility_status="unknown",
                    step_detail="已忽略",
                    error_message=None,
                )
            )
        db.commit()
        return ConfirmDeleteRecoveryResponse(
            total=len(authorized_logs),
            success_count=len(authorized_logs),
            failed_count=0,
            results=results,
        )

    logs_by_account: dict[int, list[VisibilityLog]] = {}
    for lg in authorized_logs:
        if lg.creator_account_id is not None:
            logs_by_account.setdefault(int(lg.creator_account_id), []).append(lg)

    all_results: list[VisibilityBatchDeleteItemResult] = []
    success_count = 0
    failed_count = 0

    for acc_id, acc_logs in logs_by_account.items():
        pids = list(dict.fromkeys(lg.photo_id for lg in acc_logs))
        try:
            batch_res = batch_sync_and_delete(
                db,
                creator_account_id=acc_id,
                photo_ids=pids,
                confirm_count=len(pids),
                operator_id=current_user.id,
                current_user=current_user,
            )
            res_map = {r["photo_id"]: r for r in batch_res["results"]}
            for lg in acc_logs:
                r = res_map.get(lg.photo_id)
                if r:
                    all_results.append(VisibilityBatchDeleteItemResult(**r))
                    if r["result_status"] in ("success", "skipped"):
                        success_count += 1
                        old_err = str(lg.error_message or "").strip()
                        if not old_err.startswith(RECOVERY_DONE_TAG):
                            lg.error_message = f"{RECOVERY_DONE_TAG} {old_err}"[:2000]
                        lg.updated_by = current_user.id
                        lg.updated_at = utcnow_naive()
                    else:
                        failed_count += 1
            db.commit()
        except Exception as exc:
            for lg in acc_logs:
                failed_count += 1
                all_results.append(
                    VisibilityBatchDeleteItemResult(
                        photo_id=lg.photo_id,
                        action=lg.action,
                        result_status="failed",
                        visibility_status="unknown",
                        step_detail="补跑失败",
                        error_message=str(exc),
                    )
                )

    return ConfirmDeleteRecoveryResponse(
        total=len(authorized_logs),
        success_count=success_count,
        failed_count=failed_count,
        results=all_results,
    )
