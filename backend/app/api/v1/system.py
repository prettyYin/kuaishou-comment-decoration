from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_any_permission,
    require_permissions,
)
from app.core.rbac import (
    PROVIDER_PERMISSION_MODULE,
    SYS_ALL_DELETE_PERMS,
    SYS_ALL_READ_PERMS,
    SYS_ALL_UPDATE_PERMS,
    user_has_permissions,
)
from app.database import get_active
from app.models.auth import User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount, SystemConfig
from app.schemas.system import (
    CredentialPoolCreateRequest,
    CredentialPoolItemOut,
    CredentialPoolListResponse,
    CredentialPoolUpdateRequest,
    CredentialProvider,
    CredentialProviderPayloadRequest,
    CredentialStatusItem,
    CredentialUpdateRequest,
    KuaishouOAuthAccountOut,
    KuaishouOAuthBindRequest,
    KuaishouOAuthExchangeRequest,
    KuaishouOAuthRefreshRequest,
    KuaishouOAuthResponse,
    KuaishouOAuthUpdateRequest,
    SandbaseAgencyImportResponse,
    SandbaseClashNodesResponse,
    SandbaseClashSelectNodeRequest,
    SandbaseClashSelectNodeResponse,
    SandbaseLocalProxyDetectResponse,
    SandbaseNetworkConfigOut,
    SandbaseNetworkConfigUpdateRequest,
    SandbaseNetworkTestRequest,
    SandbaseNetworkTestResponse,
    SessionAlertConfigOut,
    SessionAlertConfigUpdateRequest,
    SystemConfigItem,
    SystemConfigsUpdateRequest,
    WebQrSessionStatusResponse,
    WebQrStartRequest,
)
from app.services.sandbase import (
    SANDBASE_HIDDEN_CONFIG_KEYS,
    detect_local_proxy,
    fetch_clash_nodes,
    get_sandbase_network_config,
    import_agency_yaml,
    save_sandbase_network_config,
    select_clash_node,
    test_sandbase_network,
)
from app.services.session_guard import (
    SYS_KEY_SESSION_ALERT_ENABLED,
    SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS,
    SYS_KEY_SESSION_ALERT_STATE,
    get_session_alert_config,
)
from app.services.credential_pool import (
    create_pool_item,
    delete_pool_item,
    get_web_qr_session_status,
    list_pool_items,
    mask_pool_item,
    start_web_qr_session,
    test_pool_item,
    update_pool_item,
)
from app.services.kuaishou_oauth import (
    bind_oauth_account,
    clear_credential,
    exchange_auth_code,
    list_masked_credentials,
    list_oauth_accounts,
    refresh_access_token,
    refresh_oauth_account,
    save_encrypted_credential,
    serialize_oauth_account,
    sync_account_advertisers,
    update_oauth_account,
)

router = APIRouter(prefix="/system", tags=["system"])


def _assert_provider_perm(user: User, provider: str, action: str) -> str:
    mod = PROVIDER_PERMISSION_MODULE.get(provider)
    if not mod:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的凭据类型: {provider}",
        )
    perm_code = f"{mod}:{action}"
    if not user_has_permissions(user, (perm_code,)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required permission: {perm_code}",
        )
    return perm_code


@router.get("/credentials", response_model=list[CredentialStatusItem])
def get_credentials(
    current_user: User = Depends(
        require_any_permission(
            "sys_oauth:read",
            "sys_sandbase:read",
            "sys_haichuang:read",
            "sys_dsp_web:read",
        )
    ),
    db: Session = Depends(get_db),
) -> list[CredentialStatusItem]:
    items = list_masked_credentials(db)
    return [
        item
        for item in items
        if item.provider in PROVIDER_PERMISSION_MODULE
        and user_has_permissions(
            current_user, (f"{PROVIDER_PERMISSION_MODULE[item.provider]}:read",)
        )
    ]


@router.put("/credentials", response_model=CredentialStatusItem)
def update_credential(
    request_body: CredentialUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CredentialStatusItem:
    _assert_provider_perm(current_user, request_body.provider, "update")
    save_encrypted_credential(
        db,
        provider=request_body.provider,
        payload=request_body.payload,
        meta=request_body.meta,
        updated_by=current_user.id,
        merge_existing=True,
    )
    items = list_masked_credentials(db)
    for item in items:
        if item.provider == request_body.provider:
            return item
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider not found.")


@router.put("/credentials/{provider}", response_model=CredentialStatusItem)
def update_credential_by_provider(
    provider: CredentialProvider,
    request_body: CredentialProviderPayloadRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CredentialStatusItem:
    _assert_provider_perm(current_user, provider, "update")
    save_encrypted_credential(
        db,
        provider=provider,
        payload=request_body.payload,
        meta=request_body.meta,
        updated_by=current_user.id,
        merge_existing=True,
    )
    items = list_masked_credentials(db)
    for item in items:
        if item.provider == provider:
            return item
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider not found.")


@router.delete("/credentials/{provider}")
def delete_credential_by_provider(
    provider: CredentialProvider,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _assert_provider_perm(current_user, provider, "delete")
    deleted = clear_credential(db, provider, deleted_by=current_user.id)
    return {"success": True, "deleted": deleted}


# ---------------------------------------------------------------------------
# Multi-account Credential Pool (SandBase / 嗨创 / Web Sessions)
# ---------------------------------------------------------------------------
@router.get("/credential-pool/{provider}", response_model=CredentialPoolListResponse)
def get_credential_pool(
    provider: CredentialProvider,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CredentialPoolListResponse:
    _assert_provider_perm(current_user, provider, "read")
    rows = list_pool_items(db, provider)
    masked = [CredentialPoolItemOut(**mask_pool_item(r)) for r in rows]
    total_balance: str | None = None
    if provider == "yunyeka":
        bal_sum = Decimal("0")
        has_bal = False
        for r in rows:
            if not r.is_active:
                continue
            raw_b = (r.meta or {}).get("balance")
            if raw_b is not None and str(raw_b).strip() != "":
                try:
                    bal_sum += Decimal(str(raw_b).replace(",", "").strip())
                    has_bal = True
                except Exception:
                    pass
        if has_bal:
            total_balance = str(bal_sum)
    return CredentialPoolListResponse(
        provider=provider,
        total=len(masked),
        items=masked,
        total_balance=total_balance,
    )


@router.post("/credential-pool/{provider}", response_model=CredentialPoolItemOut)
def create_credential_pool_item(
    provider: CredentialProvider,
    request_body: CredentialPoolCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CredentialPoolItemOut:
    _assert_provider_perm(current_user, provider, "create")
    try:
        item = create_pool_item(
            db,
            provider=provider,
            label=request_body.label or "",
            payload=request_body.payload,
            public_identifier=request_body.public_identifier,
            meta=request_body.meta,
            is_active=request_body.is_active,
            created_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return CredentialPoolItemOut(**mask_pool_item(item))


@router.put("/credential-pool/{item_id}", response_model=CredentialPoolItemOut)
def update_credential_pool_item(
    item_id: int,
    request_body: CredentialPoolUpdateRequest,
    current_user: User = Depends(require_any_permission(*SYS_ALL_UPDATE_PERMS)),
    db: Session = Depends(get_db),
) -> CredentialPoolItemOut:
    item = get_active(db, CredentialPoolItem, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据条目不存在")
    _assert_provider_perm(current_user, item.provider, "update")
    try:
        updated = update_pool_item(
            db,
            item,
            label=request_body.label,
            payload=request_body.payload,
            public_identifier=request_body.public_identifier,
            meta=request_body.meta,
            sort_order=request_body.sort_order,
            is_active=request_body.is_active,
            updated_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return CredentialPoolItemOut(**mask_pool_item(updated))


@router.post("/credential-pool/{item_id}/test", response_model=CredentialPoolItemOut)
def test_credential_pool_item(
    item_id: int,
    current_user: User = Depends(require_any_permission(*SYS_ALL_UPDATE_PERMS)),
    db: Session = Depends(get_db),
) -> CredentialPoolItemOut:
    item = get_active(db, CredentialPoolItem, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据条目不存在")
    _assert_provider_perm(current_user, item.provider, "update")
    tested = test_pool_item(db, item)
    return CredentialPoolItemOut(**mask_pool_item(tested))


@router.delete("/credential-pool/{item_id}")
def delete_credential_pool_item(
    item_id: int,
    current_user: User = Depends(require_any_permission(*SYS_ALL_DELETE_PERMS)),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    item = get_active(db, CredentialPoolItem, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据条目不存在")
    _assert_provider_perm(current_user, item.provider, "delete")
    delete_pool_item(db, item, deleted_by=current_user.id)
    return {"success": True}


# ---------------------------------------------------------------------------
# Web QR Login for Kuaishou DSP Web / Live Web Sessions
# ---------------------------------------------------------------------------
@router.post("/web-login/{provider}/qr/start", response_model=WebQrSessionStatusResponse)
def start_web_qr_login(
    provider: CredentialProvider,
    request_body: WebQrStartRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WebQrSessionStatusResponse:
    target_item_id = request_body.target_item_id if request_body else None
    _assert_provider_perm(
        current_user,
        provider,
        "relogin" if target_item_id is not None else "create",
    )
    if target_item_id is not None:
        target_item = db.get(CredentialPoolItem, target_item_id)
        if target_item is None or target_item.provider != provider:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="凭据条目不存在"
            )
    try:
        res = start_web_qr_session(
            provider,
            label=request_body.label if request_body else None,
            target_item_id=target_item_id,
            brand_id=request_body.brand_id if request_body else None,
        )
        return WebQrSessionStatusResponse(**res)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/web-login/qr/{session_id}/status", response_model=WebQrSessionStatusResponse)
def poll_web_qr_login_status(
    session_id: str,
    current_user: User = Depends(
        require_any_permission("sys_dsp_web:create", "sys_dsp_web:relogin")
    ),
    db: Session = Depends(get_db),
) -> WebQrSessionStatusResponse:
    try:
        res = get_web_qr_session_status(db, session_id, created_by=current_user.id)
        return WebQrSessionStatusResponse(**res)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Kuaishou Marketing Platform Multi-Account OAuth (Linked to Brand)
# ---------------------------------------------------------------------------
@router.get("/kuaishou-accounts", response_model=list[KuaishouOAuthAccountOut])
def get_kuaishou_oauth_accounts(
    brand_id: int | None = Query(default=None),
    _: User = Depends(
        require_any_permission(
            "sys_oauth:read",
            "sys_creator:read",
            "automation:read",
            "material:read",
            "visibility:read",
        )
    ),
    db: Session = Depends(get_db),
) -> list[KuaishouOAuthAccountOut]:
    rows = list_oauth_accounts(db, brand_id=brand_id)
    return [KuaishouOAuthAccountOut(**r) for r in rows]


@router.post("/kuaishou-accounts/bind", response_model=KuaishouOAuthAccountOut)
def bind_kuaishou_oauth_account(
    request_body: KuaishouOAuthBindRequest,
    current_user: User = Depends(require_permissions("sys_oauth:create")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthAccountOut:
    try:
        acc = bind_oauth_account(
            db,
            account_name=request_body.account_name,
            brand_id=request_body.brand_id,
            auth_code=request_body.auth_code,
            created_by=current_user.id,
        )
        return KuaishouOAuthAccountOut(**serialize_oauth_account(db, acc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"快手账户授权失败: {exc}",
        ) from exc


@router.put("/kuaishou-accounts/{account_id}", response_model=KuaishouOAuthAccountOut)
def update_kuaishou_oauth_account(
    account_id: int,
    request_body: KuaishouOAuthUpdateRequest,
    current_user: User = Depends(require_permissions("sys_oauth:update")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthAccountOut:
    acc = get_active(db, KuaishouOAuthAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="快手授权账户不存在")
    fields_set = request_body.model_fields_set
    try:
        updated = update_oauth_account(
            db,
            acc,
            account_name=request_body.account_name,
            brand_id=request_body.brand_id if "brand_id" in fields_set else ...,
            auth_code=request_body.auth_code,
            updated_by=current_user.id,
        ) if "brand_id" in fields_set else update_oauth_account(
            db,
            acc,
            account_name=request_body.account_name,
            auth_code=request_body.auth_code,
            updated_by=current_user.id,
        )
        return KuaishouOAuthAccountOut(**serialize_oauth_account(db, updated))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"更新快手授权账户失败: {exc}",
        ) from exc


@router.post("/kuaishou-accounts/{account_id}/sync-advertisers", response_model=KuaishouOAuthAccountOut)
def sync_kuaishou_oauth_account_advertisers(
    account_id: int,
    _: User = Depends(require_permissions("sys_oauth:update")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthAccountOut:
    acc = db.get(KuaishouOAuthAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="快手授权账户不存在")
    try:
        updated = sync_account_advertisers(db, acc)
        return KuaishouOAuthAccountOut(**serialize_oauth_account(db, updated))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"同步广告主失败: {exc}",
        ) from exc


@router.post("/kuaishou-accounts/{account_id}/refresh", response_model=KuaishouOAuthAccountOut)
def refresh_kuaishou_oauth_account(
    account_id: int,
    _: User = Depends(require_permissions("sys_oauth:update")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthAccountOut:
    acc = db.get(KuaishouOAuthAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="快手授权账户不存在")
    try:
        updated = refresh_oauth_account(db, acc)
        return KuaishouOAuthAccountOut(**serialize_oauth_account(db, updated))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"刷新授权失败: {exc}",
        ) from exc


@router.delete("/kuaishou-accounts/{account_id}")
def delete_kuaishou_oauth_account(
    account_id: int,
    current_user: User = Depends(require_permissions("sys_oauth:delete")),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    acc = get_active(db, KuaishouOAuthAccount, account_id)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="快手授权账户不存在")
    mark_soft_deleted(acc, current_user.id)
    db.commit()
    return {"success": True}


# ---------------------------------------------------------------------------
# Legacy OAuth exchange / refresh endpoints (kept for backward compatibility)
# ---------------------------------------------------------------------------
@router.post("/kuaishou-oauth/exchange", response_model=KuaishouOAuthResponse)
def oauth_exchange(
    request_body: KuaishouOAuthExchangeRequest,
    current_user: User = Depends(require_permissions("sys_oauth:create")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthResponse:
    try:
        result = exchange_auth_code(
            db,
            auth_code=request_body.auth_code,
            app_id=request_body.app_id,
            secret=request_body.secret,
            advertiser_id=request_body.advertiser_id,
            updated_by=current_user.id,
        )
        return KuaishouOAuthResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Kuaishou OAuth exchange error: {exc}",
        ) from exc


@router.post("/kuaishou-oauth/refresh", response_model=KuaishouOAuthResponse)
def oauth_refresh(
    request_body: KuaishouOAuthRefreshRequest | None = Body(default=None),
    current_user: User = Depends(require_permissions("sys_oauth:update")),
    db: Session = Depends(get_db),
) -> KuaishouOAuthResponse:
    body = request_body or KuaishouOAuthRefreshRequest()
    try:
        result = refresh_access_token(
            db,
            app_id=body.app_id,
            secret=body.secret,
            refresh_token=body.refresh_token,
            updated_by=current_user.id,
        )
        return KuaishouOAuthResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Kuaishou OAuth refresh error: {exc}",
        ) from exc


def _to_sandbase_network_out(cfg: dict) -> SandbaseNetworkConfigOut:
    return SandbaseNetworkConfigOut(
        base_url=cfg["base_url"],
        custom_base_url=cfg["custom_base_url"],
        base_url_source=cfg["base_url_source"],
        proxy_url_masked=cfg["proxy_url_masked"],
        has_proxy=cfg["has_proxy"],
        proxy_source=cfg["proxy_source"],
        effective_mode=cfg["effective_mode"],
        route_label=cfg["route_label"],
        clash_controller_url=cfg.get("clash_controller_url"),
        has_clash_secret=bool(cfg.get("has_clash_secret")),
        agency_yaml_exists=bool(cfg.get("agency_yaml_exists")),
        selected_group=cfg.get("selected_group"),
        selected_node=cfg.get("selected_node"),
        clash_groups=cfg.get("clash_groups") or [],
        clash_nodes=cfg.get("clash_nodes") or [],
    )


@router.get("/sandbase/network", response_model=SandbaseNetworkConfigOut)
def get_sandbase_network(
    _: User = Depends(require_permissions("sys_sandbase:read")),
    db: Session = Depends(get_db),
) -> SandbaseNetworkConfigOut:
    return _to_sandbase_network_out(get_sandbase_network_config(db))


@router.put("/sandbase/network", response_model=SandbaseNetworkConfigOut)
def update_sandbase_network(
    request_body: SandbaseNetworkConfigUpdateRequest,
    current_user: User = Depends(require_permissions("sys_sandbase:update")),
    db: Session = Depends(get_db),
) -> SandbaseNetworkConfigOut:
    try:
        cfg = save_sandbase_network_config(
            db,
            base_url=request_body.base_url,
            proxy_url=request_body.proxy_url,
            clear_proxy=request_body.clear_proxy,
            operator_id=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _to_sandbase_network_out(cfg)


@router.post("/sandbase/network/test", response_model=SandbaseNetworkTestResponse)
def test_sandbase_network_endpoint(
    request_body: SandbaseNetworkTestRequest = Body(default_factory=SandbaseNetworkTestRequest),
    _: User = Depends(require_permissions("sys_sandbase:update")),
    db: Session = Depends(get_db),
) -> SandbaseNetworkTestResponse:
    try:
        res = test_sandbase_network(
            db,
            base_url=request_body.base_url,
            proxy_url=request_body.proxy_url,
            clear_proxy=request_body.clear_proxy,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SandbaseNetworkTestResponse(**res)


@router.get("/sandbase/network/detect-local", response_model=SandbaseLocalProxyDetectResponse)
def detect_sandbase_local_proxy_endpoint(
    _: User = Depends(require_permissions("sys_sandbase:update")),
) -> SandbaseLocalProxyDetectResponse:
    return SandbaseLocalProxyDetectResponse(**detect_local_proxy())


@router.post("/sandbase/network/import-agency", response_model=SandbaseAgencyImportResponse)
async def import_sandbase_agency_yaml_endpoint(
    file: UploadFile = File(...),
    _: User = Depends(require_permissions("sys_sandbase:update")),
    db: Session = Depends(get_db),
) -> SandbaseAgencyImportResponse:
    filename = (file.filename or "").lower()
    if filename and not filename.endswith((".yaml", ".yml")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请上传 .yaml 或 .yml 格式的 Clash 配置文件（建议命名为 agency.yaml）",
        )
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传的配置文件为空")
    if len(raw_bytes) > 2 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="配置文件过大（超过 2MB 限制）",
        )
    try:
        res = import_agency_yaml(db, raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SandbaseAgencyImportResponse(**res)


@router.get("/sandbase/network/nodes", response_model=SandbaseClashNodesResponse)
def get_sandbase_clash_nodes_endpoint(
    _: User = Depends(require_permissions("sys_sandbase:read")),
    db: Session = Depends(get_db),
) -> SandbaseClashNodesResponse:
    return SandbaseClashNodesResponse(**fetch_clash_nodes(db))


@router.put("/sandbase/network/select-node", response_model=SandbaseClashSelectNodeResponse)
def select_sandbase_clash_node_endpoint(
    request_body: SandbaseClashSelectNodeRequest,
    _: User = Depends(require_permissions("sys_sandbase:update")),
    db: Session = Depends(get_db),
) -> SandbaseClashSelectNodeResponse:
    try:
        res = select_clash_node(
            db,
            group_name=request_body.group_name,
            node_name=request_body.node_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SandbaseClashSelectNodeResponse(**res)


@router.get("/configs", response_model=list[SystemConfigItem])
def get_system_configs(
    _: User = Depends(require_permissions("sys_params:read")),
    db: Session = Depends(get_db),
) -> list[SystemConfigItem]:
    hidden_keys = SANDBASE_HIDDEN_CONFIG_KEYS | {SYS_KEY_SESSION_ALERT_STATE}
    rows = db.scalars(
        select(SystemConfig)
        .where(SystemConfig.key.notin_(hidden_keys))
        .order_by(SystemConfig.key.asc())
    ).all()
    return [SystemConfigItem.model_validate(r) for r in rows]


@router.get("/session-alert-config", response_model=SessionAlertConfigOut)
def get_session_alert_config_endpoint(
    _: User = Depends(require_permissions("sys_session_alert:read")),
    db: Session = Depends(get_db),
) -> SessionAlertConfigOut:
    enabled, group_ids = get_session_alert_config(db)
    return SessionAlertConfigOut(enabled=enabled, feishu_group_ids=group_ids)


@router.put("/session-alert-config", response_model=SessionAlertConfigOut)
def update_session_alert_config_endpoint(
    request_body: SessionAlertConfigUpdateRequest,
    current_user: User = Depends(require_permissions("sys_session_alert:update")),
    db: Session = Depends(get_db),
) -> SessionAlertConfigOut:
    now = utcnow_naive()
    clean_ids: list[int] = []
    for gid in request_body.feishu_group_ids:
        try:
            igid = int(gid)
        except (TypeError, ValueError):
            continue
        if igid > 0 and igid not in clean_ids:
            clean_ids.append(igid)

    for key, val, desc in (
        (SYS_KEY_SESSION_ALERT_ENABLED, bool(request_body.enabled), "是否启用账号登录失效飞书告警"),
        (SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS, clean_ids, "账号登录失效飞书告警通知群ID列表"),
    ):
        cfg = db.scalar(
            select(SystemConfig)
            .execution_options(include_deleted=True)
            .where(SystemConfig.key == key)
        )
        if cfg is None:
            db.add(
                SystemConfig(
                    key=key,
                    value=val,
                    description=desc,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                    updated_at=now,
                )
            )
        else:
            if cfg.deleted_at is not None:
                cfg.deleted_at = None
                cfg.deleted_by = None
                cfg.created_by = current_user.id
            cfg.value = val
            cfg.updated_by = current_user.id
            cfg.updated_at = now
    db.commit()
    return SessionAlertConfigOut(enabled=bool(request_body.enabled), feishu_group_ids=clean_ids)


@router.put("/configs", response_model=list[SystemConfigItem])
def update_system_configs(
    request_body: SystemConfigsUpdateRequest,
    current_user: User = Depends(require_permissions("sys_params:update")),
    db: Session = Depends(get_db),
) -> list[SystemConfigItem]:
    hidden_keys = SANDBASE_HIDDEN_CONFIG_KEYS | {
        SYS_KEY_SESSION_ALERT_STATE,
        SYS_KEY_SESSION_ALERT_ENABLED,
        SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS,
    }
    existing = {
        c.key: c
        for c in db.scalars(
            select(SystemConfig).execution_options(include_deleted=True)
        ).all()
    }
    now = utcnow_naive()
    for key, value in request_body.configs.items():
        clean_key = key.strip()
        if not clean_key or clean_key in hidden_keys:
            continue
        cfg = existing.get(clean_key)
        if cfg is None:
            cfg = SystemConfig(
                key=clean_key,
                value=value,
                created_by=current_user.id,
                updated_by=current_user.id,
                updated_at=now,
            )
            db.add(cfg)
            existing[clean_key] = cfg
        else:
            if cfg.deleted_at is not None:
                cfg.deleted_at = None
                cfg.deleted_by = None
                cfg.created_by = current_user.id
            cfg.value = value
            cfg.updated_by = current_user.id
            cfg.updated_at = now
    db.commit()
    try:
        from app.core.scheduler import scheduler

        if scheduler.running:
            if "live_monitor_default_interval_sec" in request_body.configs:
                raw_iv = request_body.configs["live_monitor_default_interval_sec"]
                scheduler.reschedule_job(
                    "live_monitor_job",
                    trigger="interval",
                    seconds=max(10, int(raw_iv)),
                )
            if "yunyeka_poll_interval_sec" in request_body.configs:
                raw_pv = request_body.configs["yunyeka_poll_interval_sec"]
                scheduler.reschedule_job(
                    "yunyeka_order_poll_job",
                    trigger="interval",
                    seconds=max(5, int(raw_pv)),
                )
    except Exception:
        pass
    rows = db.scalars(
        select(SystemConfig)
        .where(SystemConfig.key.notin_(hidden_keys))
        .order_by(SystemConfig.key.asc())
    ).all()
    return [SystemConfigItem.model_validate(r) for r in rows]
