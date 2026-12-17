from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_brand_access,
    get_db,
    require_permissions,
    resolve_list_brand_filter,
    resolve_target_brand_id,
)
from app.models.auth import Brand, User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.live import FeishuNotificationGroup, LiveRoom, LiveStatusLog
from app.models.system import SystemConfig
from app.schemas.common import MessageResponse
from app.schemas.live import (
    DspAuthorizedTalentOut,
    LiveMonitorSettingsOut,
    LiveMonitorSettingsUpdateRequest,
    LiveRoomBatchImportDspRequest,
    LiveRoomBatchImportDspResponse,
    LiveRoomBatchMonitorRequest,
    LiveRoomBatchMonitorResponse,
    LiveRoomCheckAllResponse,
    LiveRoomCreateRequest,
    LiveRoomOut,
    LiveRoomUpdateRequest,
    LiveStatusLogOut,
)
from app.services.live_monitor import (
    _extract_id_from_url,
    _get_live_web_cookie,
    _get_system_config_value,
    apply_probe_result,
    check_single_room_now,
    list_dsp_authorized_talents,
    parse_live_input,
    probe_dsp_authorized_batch,
    probe_public_web_room,
    probe_public_web_rooms_batch,
    resolve_kuaishou_live_eid,
    resolve_kuaishou_live_eids_background,
    seed_room_adv_hint,
)

router = APIRouter(prefix="/live", tags=["live"])


def _parse_room_feishu_ids(room: LiveRoom) -> list[int]:
    ids: list[int] = []
    raw_json = getattr(room, "feishu_group_ids_json", None)
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                for x in parsed:
                    if str(x).isdigit() and int(x) > 0 and int(x) not in ids:
                        ids.append(int(x))
        except Exception:
            pass
    if room.feishu_group_id is not None and room.feishu_group_id not in ids:
        ids.insert(0, int(room.feishu_group_id))
    return ids


def _merge_and_validate_feishu_ids(
    db: Session,
    current_user: User,
    target_brand_id: int | None,
    feishu_group_ids: list[int] | None,
    feishu_group_id: int | None,
) -> list[int]:
    merged: list[int] = []
    for x in feishu_group_ids or []:
        if str(x).isdigit() and int(x) > 0 and int(x) not in merged:
            merged.append(int(x))
    if feishu_group_id is not None and feishu_group_id > 0 and feishu_group_id not in merged:
        merged.insert(0, int(feishu_group_id))
    if not merged:
        return []
    grps = db.scalars(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id.in_(merged))
    ).all()
    grp_map = {g.id: g for g in grps}
    for gid in merged:
        grp = grp_map.get(gid)
        if grp is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="指定的飞书通知组不存在"
            )
        assert_brand_access(current_user, grp.brand_id)
        if target_brand_id is not None and grp.brand_id is not None and grp.brand_id != target_brand_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="飞书通知组与直播间所属品牌不一致",
            )
    return merged


def _serialize_room(db: Session, room: LiveRoom, group_name_map: dict[int, str] | None = None) -> LiveRoomOut:
    fids = _parse_room_feishu_ids(room)
    group_name: str | None = None
    if fids:
        if group_name_map is not None:
            names = [group_name_map[gid] for gid in fids if gid in group_name_map]
        else:
            grps = db.scalars(
                select(FeishuNotificationGroup).where(
                    FeishuNotificationGroup.id.in_(fids)
                )
            ).all()
            gmap = {g.id: g.name for g in grps}
            names = [gmap[gid] for gid in fids if gid in gmap]
        group_name = "、".join(names) if names else None

    out = LiveRoomOut.model_validate(room)
    out.feishu_group_ids = fids
    out.feishu_group_id = fids[0] if fids else room.feishu_group_id
    out.feishu_group_name = group_name
    if (
        room.source_type == "dsp_authorized"
        and room.is_monitoring
        and room.oauth_account is not None
        and room.oauth_account.status == "expired"
    ):
        out.probe_health = "paused_auth"
        if not out.last_error:
            out.last_error = (
                f"所属授权账号「{room.oauth_account.account_name}」令牌已过期，已暂停监控，恢复授权后自动继续"
            )
    return out


@router.get("/rooms", response_model=list[LiveRoomOut])
def list_live_rooms(
    brand_id: int | None = Query(default=None),
    current_user: User = Depends(require_permissions("live:read")),
    db: Session = Depends(get_db),
) -> list[LiveRoomOut]:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    stmt = select(LiveRoom).options(
        selectinload(LiveRoom.brand),
        selectinload(LiveRoom.oauth_account),
    )
    if allowed_brand_ids is not None:
        stmt = stmt.where(LiveRoom.brand_id.in_(allowed_brand_ids))
    rooms = db.scalars(stmt.order_by(LiveRoom.id.desc())).all()
    groups = {
        g.id: g.name for g in db.scalars(select(FeishuNotificationGroup)).all()
    }
    return [_serialize_room(db, r, groups) for r in rooms]


@router.post("/rooms", response_model=LiveRoomOut, status_code=status.HTTP_201_CREATED)
def create_live_room(
    body: LiveRoomCreateRequest,
    current_user: User = Depends(require_permissions("live:create")),
    db: Session = Depends(get_db),
) -> LiveRoomOut:
    target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    merged_fids = _merge_and_validate_feishu_ids(
        db,
        current_user,
        target_brand_id,
        body.feishu_group_ids,
        body.feishu_group_id,
    )

    try:
        parsed = parse_live_input(
            body.input_raw,
            anchor_name_override=body.anchor_name,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    resolved_kuaishou_id = parsed["kuaishou_id"]
    resolved_live_url = parsed["live_url"]
    if (
        parsed["input_type"] == "kuaishou_id"
        and parsed["user_id"]
        and str(parsed["user_id"]).isdigit()
    ):
        eid = resolve_kuaishou_live_eid(
            db, str(parsed["user_id"]), anchor_name=parsed["anchor_name"]
        )
        if eid:
            resolved_kuaishou_id = eid
            resolved_live_url = f"https://live.kuaishou.com/u/{eid}"

    room = LiveRoom(
        input_raw=parsed["input_raw"],
        input_type=parsed["input_type"],
        kuaishou_id=resolved_kuaishou_id,
        user_id=parsed["user_id"],
        anchor_name=parsed["anchor_name"],
        live_url=resolved_live_url,
        source_type=body.source_type,
        sandbase_fallback_enabled=body.sandbase_fallback_enabled,
        sandbase_only=body.sandbase_only,
        feishu_group_id=merged_fids[0] if merged_fids else None,
        feishu_group_ids_json=json.dumps(merged_fids) if merged_fids else None,
        notify_events=body.notify_events,
        is_monitoring=body.is_monitoring,
        debounce_threshold=body.debounce_threshold,
        brand_id=target_brand_id,
        created_by=current_user.id,
    )
    db.add(room)
    db.commit()
    db.refresh(room)
    try:
        room = check_single_room_now(db, room)
    except Exception:
        pass
    return _serialize_room(db, room)


@router.get("/dsp-talents", response_model=list[DspAuthorizedTalentOut])
def get_dsp_authorized_talents(
    brand_id: int | None = Query(default=None),
    refresh: bool = Query(default=False),
    current_user: User = Depends(require_permissions("live:read")),
    db: Session = Depends(get_db),
) -> list[DspAuthorizedTalentOut]:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    if allowed_brand_ids is not None and len(allowed_brand_ids) == 0:
        return []

    try:
        if brand_id is not None:
            rows = list_dsp_authorized_talents(db, brand_id=brand_id, force_refresh=refresh)
        elif allowed_brand_ids is not None:
            if len(allowed_brand_ids) == 1:
                rows = list_dsp_authorized_talents(
                    db, brand_id=allowed_brand_ids[0], force_refresh=refresh
                )
            else:
                merged_by_uid: dict[str, dict[str, Any]] = {}
                last_val_err: ValueError | None = None
                last_net_err: Exception | None = None
                any_brand_ok = False
                for bid in allowed_brand_ids:
                    try:
                        brand_rows = list_dsp_authorized_talents(
                            db, brand_id=bid, force_refresh=refresh
                        )
                        any_brand_ok = True
                        for item in brand_rows:
                            uid = item["user_id"]
                            if uid not in merged_by_uid:
                                merged_by_uid[uid] = item
                            else:
                                existing = merged_by_uid[uid]
                                if item.get("living") and not existing.get("living"):
                                    existing["living"] = True
                                if item.get("already_monitored") and not existing.get(
                                    "already_monitored"
                                ):
                                    existing["already_monitored"] = True
                    except ValueError as exc:
                        last_val_err = exc
                        continue
                    except Exception as exc:
                        last_net_err = exc
                        continue
                if not any_brand_ok:
                    if last_val_err is not None:
                        raise last_val_err
                    if last_net_err is not None:
                        raise last_net_err
                rows = sorted(
                    merged_by_uid.values(),
                    key=lambda x: (
                        not x["living"],
                        x["already_monitored"],
                        x["user_id"],
                    ),
                )
        else:
            rows = list_dsp_authorized_talents(db, brand_id=None, force_refresh=refresh)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"获取金牛授权达人列表失败: {exc}",
        ) from exc

    return [DspAuthorizedTalentOut(**r) for r in rows]


@router.post("/rooms/batch-import-dsp", response_model=LiveRoomBatchImportDspResponse)
def batch_import_dsp_rooms(
    body: LiveRoomBatchImportDspRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permissions("live:create")),
    db: Session = Depends(get_db),
) -> LiveRoomBatchImportDspResponse:
    explicit_brand_id = (
        resolve_target_brand_id(db, current_user, body.brand_id)
        if body.brand_id is not None
        else None
    )

    merged_import_fids = _merge_and_validate_feishu_ids(
        db,
        current_user,
        explicit_brand_id,
        body.feishu_group_ids,
        body.feishu_group_id,
    )
    grp_map_import: dict[int, FeishuNotificationGroup] = {}
    if merged_import_fids:
        grp_map_import = {
            g.id: g
            for g in db.scalars(
                select(FeishuNotificationGroup).where(
                    FeishuNotificationGroup.id.in_(merged_import_fids)
                )
            ).all()
        }

    resolved_items: list[tuple[Any, str, int]] = []
    involved_brand_ids: set[int] = set()
    for item in body.talents:
        uid = item.user_id.strip()
        if not uid:
            continue
        if explicit_brand_id is not None:
            room_brand_id = explicit_brand_id
        elif item.brand_id is not None:
            assert_brand_access(current_user, item.brand_id)
            room_brand_id = item.brand_id
        else:
            room_brand_id = resolve_target_brand_id(db, current_user, None)
        involved_brand_ids.add(room_brand_id)
        resolved_items.append((item, uid, room_brand_id))

    existing_by_brand: dict[int, set[str]] = {}
    if involved_brand_ids:
        existing_rooms = db.scalars(
            select(LiveRoom).where(LiveRoom.brand_id.in_(involved_brand_ids))
        ).all()
        for r in existing_rooms:
            if r.brand_id is None:
                continue
            bucket = existing_by_brand.setdefault(r.brand_id, set())
            if r.user_id and str(r.user_id).strip():
                bucket.add(str(r.user_id).strip())
            if r.kuaishou_id and str(r.kuaishou_id).strip():
                bucket.add(str(r.kuaishou_id).strip())

    created_rooms: list[LiveRoom] = []
    rooms_needing_probe: list[LiveRoom] = []
    skipped_user_ids: list[str] = []
    seen_req: set[tuple[int, str]] = set()
    now_ts = utcnow_naive()

    for item, uid, room_brand_id in resolved_items:
        brand_existing = existing_by_brand.get(room_brand_id, set())
        if uid in brand_existing or (room_brand_id, uid) in seen_req:
            skipped_user_ids.append(uid)
            continue
        seen_req.add((room_brand_id, uid))

        if item.advertiser_id:
            seed_room_adv_hint(uid, item.advertiser_id)

        anchor_nm = item.user_name.strip()[:128] or uid[:128]
        room_fids: list[int] = []
        for gid in merged_import_fids:
            g_obj = grp_map_import.get(gid)
            if g_obj is not None and (g_obj.brand_id == room_brand_id or g_obj.brand_id is None):
                room_fids.append(gid)
        room_feishu_gid: int | None = room_fids[0] if room_fids else None

        initial_status = "unknown"
        live_started_at = None
        last_checked_at = None
        if item.living is not None:
            initial_status = "live" if item.living else "offline"
            last_checked_at = now_ts
            if item.living:
                live_started_at = now_ts

        room = LiveRoom(
            source_type="dsp_authorized",
            input_raw=uid,
            input_type="kuaishou_id",
            kuaishou_id=uid,
            user_id=uid,
            anchor_name=anchor_nm,
            avatar_url=item.avatar_url.strip()[:500] if item.avatar_url and item.avatar_url.strip() else None,
            live_url=f"https://live.kuaishou.com/u/{uid}",
            sandbase_fallback_enabled=False,
            sandbase_only=False,
            feishu_group_id=room_feishu_gid,
            feishu_group_ids_json=json.dumps(room_fids) if room_fids else None,
            notify_events=body.notify_events,
            debounce_threshold=body.debounce_threshold,
            is_monitoring=body.is_monitoring,
            brand_id=room_brand_id,
            oauth_account_id=item.oauth_account_id,
            current_status=initial_status,
            probe_health="ok",
            live_started_at=live_started_at,
            last_checked_at=last_checked_at,
            created_by=current_user.id,
        )
        db.add(room)
        created_rooms.append(room)
        if item.living is None:
            rooms_needing_probe.append(room)

    if created_rooms:
        db.commit()
        for room in created_rooms:
            db.refresh(room)
        if rooms_needing_probe:
            try:
                dsp_results = probe_dsp_authorized_batch(db, rooms_needing_probe)
                for room in rooms_needing_probe:
                    probe_result, source_used, detail = dsp_results.get(
                        room.id, ("check_error", "dsp_authorized", {"error": "未获取到探测结果"})
                    )
                    apply_probe_result(
                        db,
                        room,
                        probe_result,
                        source_used=source_used,
                        detail=detail,
                        error_detail=detail.get("error") if isinstance(detail, dict) else None,
                    )
                    db.refresh(room)
            except Exception:
                pass
        background_tasks.add_task(
            resolve_kuaishou_live_eids_background, [r.id for r in created_rooms]
        )

    groups = {
        g.id: g.name for g in db.scalars(select(FeishuNotificationGroup)).all()
    }
    return LiveRoomBatchImportDspResponse(
        created=[_serialize_room(db, r, groups) for r in created_rooms],
        skipped_user_ids=skipped_user_ids,
    )


@router.post("/rooms/check-all", response_model=LiveRoomCheckAllResponse)
def check_all_live_rooms(
    brand_id: int | None = Query(default=None),
    current_user: User = Depends(require_permissions("live:probe")),
    db: Session = Depends(get_db),
) -> LiveRoomCheckAllResponse:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    if allowed_brand_ids is not None and len(allowed_brand_ids) == 0:
        return LiveRoomCheckAllResponse(
            checked=0, live_count=0, offline_count=0, error_count=0
        )

    stmt = select(LiveRoom).where(LiveRoom.is_monitoring.is_(True))
    if allowed_brand_ids is not None:
        stmt = stmt.where(LiveRoom.brand_id.in_(allowed_brand_ids))
    rooms = list(db.scalars(stmt.order_by(LiveRoom.id.asc())).all())
    if not rooms:
        return LiveRoomCheckAllResponse(
            checked=0, live_count=0, offline_count=0, error_count=0
        )

    dsp_rooms = [r for r in rooms if r.source_type == "dsp_authorized"]
    public_rooms = [r for r in rooms if r.source_type != "dsp_authorized"]

    dsp_results: dict[int, tuple[str, str, dict[str, Any]]] = {}
    if dsp_rooms:
        dsp_results = probe_dsp_authorized_batch(db, dsp_rooms)

    live_count = 0
    offline_count = 0
    error_count = 0

    for r in dsp_rooms:
        probe_result, source_used, detail = dsp_results.get(
            r.id, ("check_error", "dsp_authorized", {"error": "Missing DSP result"})
        )
        updated = apply_probe_result(
            db,
            r,
            probe_result,
            source_used=source_used,
            detail=detail,
            error_detail=detail.get("error") if isinstance(detail, dict) else None,
        )
        if probe_result in ("check_error", "paused_auth"):
            error_count += 1
        elif updated.current_status == "live":
            live_count += 1
        else:
            offline_count += 1

    public_results = probe_public_web_rooms_batch(db, public_rooms)
    for r in public_rooms:
        probe_result, source_used, detail = public_results.get(
            r.id, ("check_error", "public_web", {"error": "Missing web probe result"})
        )
        updated = apply_probe_result(
            db,
            r,
            probe_result,
            source_used=source_used,
            detail=detail,
            error_detail=detail.get("error") if isinstance(detail, dict) else None,
        )
        if probe_result in ("check_error", "paused_auth"):
            error_count += 1
        elif updated.current_status == "live":
            live_count += 1
        else:
            offline_count += 1

    return LiveRoomCheckAllResponse(
        checked=len(rooms),
        live_count=live_count,
        offline_count=offline_count,
        error_count=error_count,
    )


@router.patch("/rooms/batch-monitoring", response_model=LiveRoomBatchMonitorResponse)
def batch_update_room_monitoring(
    body: LiveRoomBatchMonitorRequest,
    current_user: User = Depends(require_permissions("live:update")),
    db: Session = Depends(get_db),
) -> LiveRoomBatchMonitorResponse:
    unique_ids = list(dict.fromkeys(body.room_ids))
    rooms = list(
        db.scalars(select(LiveRoom).where(LiveRoom.id.in_(unique_ids))).all()
    )
    for r in rooms:
        assert_brand_access(current_user, r.brand_id)
    for r in rooms:
        r.is_monitoring = body.is_monitoring
        r.updated_by = current_user.id
    if rooms:
        db.commit()
    return LiveRoomBatchMonitorResponse(
        updated_count=len(rooms),
        is_monitoring=body.is_monitoring,
    )


@router.patch("/rooms/{room_id}", response_model=LiveRoomOut)
def update_live_room(
    room_id: int,
    body: LiveRoomUpdateRequest,
    current_user: User = Depends(require_permissions("live:update")),
    db: Session = Depends(get_db),
) -> LiveRoomOut:
    room = db.scalar(select(LiveRoom).where(LiveRoom.id == room_id))
    if room is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="直播间不存在")
    assert_brand_access(current_user, room.brand_id)

    data = body.model_dump(exclude_unset=True)
    target_brand_id = room.brand_id
    if "brand_id" in data and data["brand_id"] is not None:
        new_brand_id = int(data["brand_id"])
        brand = db.scalar(select(Brand).where(Brand.id == new_brand_id))
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="所属品牌不存在"
            )
        assert_brand_access(current_user, new_brand_id)
        target_brand_id = new_brand_id

    if "feishu_group_ids" in data or "feishu_group_id" in data:
        raw_list = data.pop("feishu_group_ids", None)
        raw_single = data.pop("feishu_group_id", None)
        merged_upd = _merge_and_validate_feishu_ids(
            db,
            current_user,
            target_brand_id,
            raw_list if isinstance(raw_list, list) else None,
            raw_single,
        )
        room.feishu_group_id = merged_upd[0] if merged_upd else None
        room.feishu_group_ids_json = json.dumps(merged_upd) if merged_upd else None
    elif "brand_id" in data and data["brand_id"] is not None:
        old_fids = _parse_room_feishu_ids(room)
        if old_fids:
            old_grps = db.scalars(
                select(FeishuNotificationGroup).where(FeishuNotificationGroup.id.in_(old_fids))
            ).all()
            kept = [
                g.id for g in old_grps if g.brand_id is None or g.brand_id == target_brand_id
            ]
            room.feishu_group_id = kept[0] if kept else None
            room.feishu_group_ids_json = json.dumps(kept) if kept else None

    for key, val in data.items():
        if key == "anchor_name" and val:
            setattr(room, key, str(val).strip()[:128])
        elif key == "live_url" and val:
            url_str = str(val).strip()[:500]
            extracted = _extract_id_from_url(url_str)
            if extracted and not extracted.isdigit():
                room.kuaishou_id = extracted[:128]
                room.live_url = f"https://live.kuaishou.com/u/{extracted}"
            else:
                room.live_url = url_str
        else:
            setattr(room, key, val)

    room.updated_by = current_user.id
    db.commit()
    db.refresh(room)
    return _serialize_room(db, room)


@router.delete("/rooms/{room_id}", response_model=MessageResponse)
def delete_live_room(
    room_id: int,
    current_user: User = Depends(require_permissions("live:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    room = db.scalar(select(LiveRoom).where(LiveRoom.id == room_id))
    if room is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="直播间不存在")
    assert_brand_access(current_user, room.brand_id)
    mark_soft_deleted(room, current_user.id)
    db.commit()
    return MessageResponse(message="已删除直播间监控")


@router.post("/rooms/{room_id}/check-now", response_model=LiveRoomOut)
def check_room_now(
    room_id: int,
    current_user: User = Depends(require_permissions("live:probe")),
    db: Session = Depends(get_db),
) -> LiveRoomOut:
    room = db.scalar(select(LiveRoom).where(LiveRoom.id == room_id))
    if room is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="直播间不存在")
    assert_brand_access(current_user, room.brand_id)
    updated = check_single_room_now(db, room)
    return _serialize_room(db, updated)


@router.get("/rooms/{room_id}/logs", response_model=list[LiveStatusLogOut])
def get_room_logs(
    room_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_permissions("live:read")),
    db: Session = Depends(get_db),
) -> list[LiveStatusLogOut]:
    room = db.scalar(select(LiveRoom).where(LiveRoom.id == room_id))
    if room is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="直播间不存在")
    assert_brand_access(current_user, room.brand_id)
    rows = db.scalars(
        select(LiveStatusLog)
        .where(LiveStatusLog.room_id == room_id)
        .order_by(LiveStatusLog.id.desc())
        .limit(limit)
    ).all()
    return [LiveStatusLogOut.model_validate(row) for row in rows]


def _read_live_settings(db: Session) -> LiveMonitorSettingsOut:
    raw_dash = _get_system_config_value(db, "live_monitor_dashboard_refresh_sec", 30)
    raw_mon = _get_system_config_value(db, "live_monitor_default_interval_sec", 120)
    try:
        dash_sec = max(5, min(3600, int(raw_dash)))
    except Exception:
        dash_sec = 30
    try:
        mon_sec = max(10, int(raw_mon))
    except Exception:
        mon_sec = 120
    return LiveMonitorSettingsOut(
        dashboard_refresh_sec=dash_sec,
        monitor_interval_sec=mon_sec,
    )


@router.get("/settings", response_model=LiveMonitorSettingsOut)
def get_live_settings(
    _: User = Depends(require_permissions("live:read")),
    db: Session = Depends(get_db),
) -> LiveMonitorSettingsOut:
    return _read_live_settings(db)


@router.put("/settings", response_model=LiveMonitorSettingsOut)
def update_live_settings(
    body: LiveMonitorSettingsUpdateRequest,
    current_user: User = Depends(require_permissions("live:update")),
    db: Session = Depends(get_db),
) -> LiveMonitorSettingsOut:
    cfg = db.scalar(
        select(SystemConfig)
        .execution_options(include_deleted=True)
        .where(SystemConfig.key == "live_monitor_dashboard_refresh_sec")
    )
    if cfg is None:
        cfg = SystemConfig(
            key="live_monitor_dashboard_refresh_sec",
            value=body.dashboard_refresh_sec,
            description="直播监控看板页面自动刷新间隔（秒）",
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        db.add(cfg)
    else:
        if cfg.deleted_at is not None:
            cfg.deleted_at = None
            cfg.deleted_by = None
            cfg.created_by = current_user.id
        cfg.value = body.dashboard_refresh_sec
        cfg.updated_by = current_user.id
    db.commit()
    return _read_live_settings(db)
