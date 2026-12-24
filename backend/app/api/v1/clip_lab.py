"""Local clip workflow, scoped to the active brand and product on every request."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from app.api.deps import (
    DEMO_BRAND_CODE, apply_brand_scope, assert_brand_access, assert_not_pure_viewer,
    get_db, is_super_admin, require_permissions,
)
from app.config import settings
from app.core.rbac import is_admin_or_super, user_has_permissions
from app.models import (
    Brand, BrandSpu, ClipGroupLabel, ClipJob, ClipRevision, ClipSource, ClipUpload, User, utcnow_naive,
)
from app.schemas.clip_lab import (
    ClipDelete,
    ClipBatch, ClipCreator, ClipCutsIn, ClipDetail, ClipExportIn, ClipExportOut, ClipFilters, ClipList, ClipSourceOut,
    ClipOneTakeIn, ClipOriginalItem, ClipPortraitChoices, ClipReplacementIn,
    ClipActionSequence, ClipGroupLabelIn, ClipGroupMatch, ClipGroupOut, ClipGroupsOut, ClipShotRange,
    ClipCleanOut, ClipCleanTrial, ClipCloudIn, ClipCloudJob, ClipLineEdit, ClipScriptOut, ClipStatus,
    ClipUploaded, ClipUploadIn, ClipUploadOut, VolcKeyIn, VolcKeyStatus,
)
from app.services import clip_originals as originals, clip_portraits, clip_volcengine as volc
from app.services.clip_groups import MIN_SECONDS, reused
from app.services.clip_actions import material_groups
from app.services.clip_thumbnails import MANIFEST, sheet_name
from app.services.clip_lab_storage import (
    describe_upload, finish_upload, media_path, read_times, write_part,
)

router = APIRouter(prefix="/clip-lab", tags=["剪辑工作台"])
PRIVATE_MEDIA = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
DB = Annotated[Session, Depends(get_db)]
Reader = Annotated[User, Depends(require_permissions("clip_lab:read"))]
Importer = Annotated[User, Depends(require_permissions("clip_lab:read", "clip_lab:import"))]
Editor = Annotated[User, Depends(require_permissions("clip_lab:read", "clip_lab:annotate"))]
Exporter = Annotated[User, Depends(require_permissions("clip_lab:read", "clip_lab:export"))]


def _check_product(db: Session, user: User, brand_id: int, spu_id: int) -> None:
    assert_not_pure_viewer(user)
    assert_brand_access(user, brand_id)
    allowed = db.scalar(
        select(BrandSpu.id).join(Brand, BrandSpu.brand_id == Brand.id).where(
            BrandSpu.id == spu_id, Brand.id == brand_id, Brand.is_active.is_(True),
            BrandSpu.is_active.is_(True), Brand.code != DEMO_BRAND_CODE,
        )
    )
    if not allowed:
        raise HTTPException(404, "品牌或商品不存在，或已停用")


def _upload(db: Session, user: User, upload_id: int) -> ClipUpload:
    item = db.get(ClipUpload, upload_id)
    if item is None or item.created_by != user.id:
        raise HTTPException(404, "上传任务不存在")
    _check_product(db, user, item.brand_id, item.spu_id)
    if item.expires_at <= utcnow_naive() and item.source_id is None:
        raise HTTPException(410, "上传已过期，请重新选择文件")
    return item


@router.post("/uploads")
def begin_upload(payload: ClipUploadIn, user: Importer, db: DB) -> ClipUploadOut:
    _check_product(db, user, payload.brand_id, payload.spu_id)
    item = ClipUpload(
        destination=payload.destination,
        brand_id=payload.brand_id, spu_id=payload.spu_id, created_by=user.id,
        original_name=payload.filename, batch_id=payload.batch_id,
        size_bytes=payload.size_bytes, upload_key=uuid4().hex,
        expires_at=utcnow_naive() + timedelta(days=1),
    )
    db.add(item)
    db.commit()
    return describe_upload(item)


@router.get("/uploads/{upload_id}")
def upload_state(upload_id: int, user: Importer, db: DB) -> ClipUploadOut:
    return describe_upload(_upload(db, user, upload_id))


@router.put("/uploads/{upload_id}/parts/{n}")
def upload_part(upload_id: int, n: int, file: UploadFile, user: Importer, db: DB) -> dict[str, bool]:
    write_part(_upload(db, user, upload_id), n, file)
    return {"ok": True}


@router.post("/uploads/{upload_id}/complete")
def complete(upload_id: int, user: Importer, db: DB) -> ClipUploaded:
    return finish_upload(db, _upload(db, user, upload_id))


def _sources(db: Session, user: User, brand_id: int | None = None):
    assert_not_pure_viewer(user)
    stmt = (
        select(ClipSource, ClipJob, ClipRevision, Brand.name, BrandSpu.name, User.display_name)
        .join(Brand, ClipSource.brand_id == Brand.id)
        .join(BrandSpu, and_(BrandSpu.id == ClipSource.spu_id, BrandSpu.brand_id == Brand.id))
        .join(User, ClipSource.created_by == User.id)
        .join(ClipJob, and_(ClipJob.source_id == ClipSource.id, ClipJob.kind == "analyze"))
        .outerjoin(ClipRevision, and_(
            ClipRevision.source_id == ClipSource.id, ClipRevision.version == ClipSource.version
        ))
        .where(Brand.is_active.is_(True), BrandSpu.is_active.is_(True),
               Brand.code != DEMO_BRAND_CODE)
    )
    return apply_brand_scope(stmt, ClipSource.brand_id, user, brand_id, db)


def _one(db: Session, user: User, source_id: int, *, ready: bool = False):
    row = db.execute(_sources(db, user).where(ClipSource.id == source_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "成片不存在或无权访问")
    if ready and row[1].status != "ready":
        raise HTTPException(409, "该成片尚未完成分析")
    return row


def _summary(row) -> ClipSourceOut:
    source, job, revision, brand_name, spu_name, creator_name = row
    return ClipSourceOut(
        id=source.id, brand_id=source.brand_id, spu_id=source.spu_id,
        brand_name=brand_name, spu_name=spu_name, creator_name=creator_name,
        created_by=source.created_by, created_at=source.created_at.replace(tzinfo=timezone.utc),
        original_name=source.original_name, size_bytes=source.size_bytes,
        status=job.status, progress=job.progress, error=job.error,
        segment_count=len(revision.cuts) + 1 if revision else 0,
        confirmed=revision is not None and revision.kind == "confirmed",
        **(source.stream_info or {}),
    )


@router.get("/filters")
def filters(db: DB, user: Reader) -> ClipFilters:
    visible = _sources(db, user).where(ClipSource.removed_at.is_(None), ClipSource.destination != "material")
    authors = visible.with_only_columns(ClipSource.created_by, User.display_name).distinct().order_by(User.display_name)
    batches = (
        select(ClipUpload.batch_id, func.min(ClipUpload.created_at), func.count(ClipUpload.source_id.distinct()))
        .where(ClipUpload.source_id.in_(visible.with_only_columns(ClipSource.id)))
        .group_by(ClipUpload.batch_id).order_by(func.max(ClipUpload.id).desc()).limit(100)
    )
    return ClipFilters(
        creators=[ClipCreator(id=uid, name=name) for uid, name in db.execute(authors)],
        batches=[
            ClipBatch(id=batch, created_at=start.replace(tzinfo=timezone.utc), count=count)
            for batch, start, count in db.execute(batches)
        ],
    )


@router.get("/sources")
def sources(
    db: DB, user: Reader, page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    brand_id: int | None = None, spu_id: int | None = None, search: str | None = None,
    status: ClipStatus | None = None, batch_id: str | None = None, created_by: int | None = None,
    date_from: date | None = None, date_to: date | None = None,
) -> ClipList:
    stmt = _sources(db, user, brand_id).where(ClipSource.removed_at.is_(None), ClipSource.destination != "material")
    if spu_id is not None:
        stmt = stmt.where(ClipSource.spu_id == spu_id)
    if search and search.strip():
        stmt = stmt.where(ClipSource.original_name.icontains(search.strip(), autoescape=True))
    if status:
        stmt = stmt.where(ClipJob.status == status)
    if created_by is not None:
        stmt = stmt.where(ClipSource.created_by == created_by)
    if batch_id:
        stmt = stmt.where(ClipSource.id.in_(
            select(ClipUpload.source_id).where(ClipUpload.batch_id == batch_id)
        ))
    if date_from:
        stmt = stmt.where(ClipSource.created_at >=
                          datetime.combine(date_from, time.min).astimezone(timezone.utc).replace(tzinfo=None))
    if date_to:
        stmt = stmt.where(ClipSource.created_at <=
                          datetime.combine(date_to, time.max).astimezone(timezone.utc).replace(tzinfo=None))

    total = db.scalar(stmt.with_only_columns(func.count(ClipSource.id))) or 0
    rows = db.execute(stmt.order_by(ClipSource.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return ClipList(items=[_summary(row) for row in rows], total=total)


def _check_removal(user, ids, rows):
    if len(rows) != len(ids):
        raise HTTPException(409, "部分条目已删除或不可见，请刷新后重试")
    if not is_admin_or_super(user) and any(s.created_by != user.id for s, *_ in rows):
        raise HTTPException(403, "只能删除自己导入的内容")


@router.post("/sources/delete")
def remove_sources(payload: ClipDelete, db: DB, user: Importer):
    ids = set(payload.ids)
    rows = db.execute(_sources(db, user).where(ClipSource.id.in_(ids), ClipSource.removed_at.is_(None),
                                            ClipSource.destination != "material")).all()
    _check_removal(user, ids, rows)
    changed = db.execute(update(ClipSource).where(ClipSource.id.in_(ids), ClipSource.removed_at.is_(None),
                         ClipSource.deleted_at.is_(None)).values(removed_at=utcnow_naive()))
    if changed.rowcount != len(ids):
        db.rollback()
        raise HTTPException(409, "原片列表已变化，请刷新重试")
    db.commit()
    return {"deleted": len(ids)}


@router.get("/sources/{source_id}")
def detail(source_id: int, db: DB, user: Reader) -> ClipDetail:
    row = _one(db, user, source_id)
    source, _, revision = row[:3]
    original = db.scalar(select(ClipRevision.cuts).where(
        ClipRevision.source_id == source.id, ClipRevision.kind == "original"
    ))
    confirmed = db.scalar(select(ClipRevision.cuts).where(
        ClipRevision.source_id == source.id, ClipRevision.kind == "confirmed"
    ).order_by(ClipRevision.version.desc()).limit(1))
    try:
        times = read_times(source.work_key) if source.work_key else []
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(409, "找不到有效帧索引，请检查媒体目录") from exc
    return ClipDetail(
        **_summary(row).model_dump(), frame_times_ms=times, version=source.version,
        cuts=revision.cuts if revision else [], original_cuts=original or [],
        confirmed_cuts=confirmed, engine=(source.stream_info or {}).get("engine", ""),
        script_enabled=settings.CLIP_SCRIPTS, clean_enabled=settings.CLIP_CLEAN and source.destination != "material",
        can_review=can_review(user, source),
    )


@router.post("/sources/{source_id}/retry")
def retry(source_id: int, db: DB, user: Importer) -> ClipDetail:
    job = _one(db, user, source_id)[1]
    changed = db.execute(
        update(ClipJob).where(ClipJob.id == job.id, ClipJob.status == "failed")
        .values(status="queued", progress=0, error=None)
    )
    if not changed.rowcount:
        raise HTTPException(409, "只能重试处理失败的任务")
    db.commit()
    return detail(source_id, db, user)


def _media(source: ClipSource, filename: str, mime: str) -> FileResponse:
    path = media_path(f"{source.work_key}/{filename}")
    if not path.is_file():
        raise HTTPException(404, "预览文件不存在")
    return FileResponse(path, media_type=mime, headers=PRIVATE_MEDIA)


@router.get("/sources/{source_id}/cover")
def cover(source_id: int, db: DB, user: Reader) -> FileResponse:
    return _media(_one(db, user, source_id, ready=True)[0], "cover.jpg", "image/jpeg")


@router.get("/sources/{source_id}/preview")
def preview(source_id: int, db: DB, user: Reader) -> FileResponse:
    return _media(_one(db, user, source_id, ready=True)[0], "preview.mp4", "video/mp4")


@router.get("/sources/{source_id}/thumbnails")
def thumbnail_index(source_id: int, db: DB, user: Reader) -> Response:
    source = _one(db, user, source_id, ready=True)[0]
    if not media_path(f"{source.work_key}/{MANIFEST}").is_file():
        return JSONResponse(None, headers=PRIVATE_MEDIA)
    return _media(source, MANIFEST, "application/json")


@router.get("/sources/{source_id}/thumbnails/{page}")
def thumbnail_sheet(source_id: int, page: int, db: DB, user: Reader) -> FileResponse:
    source = _one(db, user, source_id, ready=True)[0]
    return _media(source, sheet_name(page), "image/jpeg")


@router.get("/sources/{source_id}/frames/{n}")
def frame(source_id: int, n: int, db: DB, user: Reader) -> Response:
    source = _one(db, user, source_id, ready=True)[0]
    if not 0 <= n < source.stream_info["frame_count"]:
        raise HTTPException(400, "帧号超出范围")
    from app.services.clip_engine import frame_jpeg

    db.commit()
    try:
        data = frame_jpeg(media_path(source.storage_key), media_path(source.work_key), n)
    except (OSError, RuntimeError, IndexError) as exc:
        raise HTTPException(409, f"无法解码第 {n} 帧，请检查原片或索引") from exc
    return Response(data, media_type="image/jpeg", headers={**PRIVATE_MEDIA, "X-Frame-Index": str(n)})


@router.patch("/sources/{source_id}/cuts")
def save_cuts(source_id: int, payload: ClipCutsIn, db: DB, user: Reader) -> ClipDetail:
    source = _one(db, user, source_id, ready=True)[0]
    if not can_review(user, source):
        raise HTTPException(403, "无权校对此视频")
    bounds = [0, *payload.cuts, source.stream_info["frame_count"]]
    if any(start >= end for start, end in zip(bounds, bounds[1:])):
        raise HTTPException(422, "切点须严格递增且位于首帧和片尾之间")
    changed = db.execute(
        update(ClipSource)
        .where(ClipSource.id == source_id, ClipSource.version == payload.version)
        .values(version=payload.version + 1)
    )
    if not changed.rowcount:
        raise HTTPException(409, "切点已更新，请刷新后再保存")
    revision = ClipRevision(
        source_id=source_id, version=payload.version + 1, created_by=user.id,
        kind="confirmed" if payload.confirm else "draft", cuts=payload.cuts,
    )
    db.add(revision)
    if source.destination == "material":
        from app.services.clip_library_jobs import schedule
        db.flush()
        # The importer can adjust cuts while speech analysis is still queued.
        # Coalesce autosaves and group against the final physical boundaries.
        group = originals.latest_group_job(db, source_id)
        if group and db.get(ClipRevision, group.revision_id).cuts != payload.cuts:
            pending = db.execute(update(ClipJob).where(
                ClipJob.id == group.id, ClipJob.status == "queued").values(revision_id=revision.id))
            if not pending.rowcount and settings.CLIP_RECOMMENDATIONS:
                db.add(ClipJob(source_id=source_id, kind="recommend", revision_id=revision.id,
                               created_by=user.id))
        schedule(db, source, revision)
    originals.enqueue(db, source, revision)
    db.commit()
    return detail(source_id, db, user)


def can_review(user, source):
    if source.destination == "material":
        return (user_has_permissions(user, ("clip_lab:annotate",)) or
                (source.created_by == user.id and user_has_permissions(user, ("clip_lab:import",))))
    return settings.CLIP_LAB_DEV and user_has_permissions(user, ("clip_lab:annotate",))


def _script_job(db: Session, user: User, source_id: int):
    source = _one(db, user, source_id, ready=True)[0]
    if not settings.CLIP_SCRIPTS:
        raise HTTPException(404, "未启用口播稿")
    job = db.scalar(select(ClipJob).where(ClipJob.source_id == source_id, ClipJob.kind == "script")
                    .order_by(ClipJob.id.desc()).limit(1))
    if job is None:
        raise HTTPException(404, "口播稿任务未创建")
    return source, job


def _script_out(job: ClipJob) -> ClipScriptOut:
    return ClipScriptOut(job_id=job.id, status=job.status, progress=job.progress, error=job.error,
                         **(job.result if job.status == "ready" else {}))


@router.get("/sources/{source_id}/script")
def script(source_id: int, db: DB, user: Reader) -> ClipScriptOut:
    return _script_out(_script_job(db, user, source_id)[1])


@router.get("/sources/{source_id}/script/tracks/{track}")
def script_track(source_id: int, track: Literal["vocals", "music"], db: DB, user: Reader) -> FileResponse:
    from app.services.clip_script import ENGINE

    source, job = _script_job(db, user, source_id)
    if job.status != "ready" or not job.result["separated"]:
        raise HTTPException(404, "分轨暂不可用")
    return _media(source, f"{ENGINE}/{track}.m4a", "audio/mp4")


@router.post("/sources/{source_id}/script/retry")
def retry_script(source_id: int, db: DB, user: Editor) -> ClipScriptOut:
    _, job = _script_job(db, user, source_id)
    changed = db.execute(update(ClipJob).where(ClipJob.id == job.id, ClipJob.status == "failed")
                         .values(status="queued", progress=0, error=None))
    if not changed.rowcount:
        raise HTTPException(409, "只能重试失败的口播稿任务")
    db.commit()
    return _script_out(job)


@router.patch("/sources/{source_id}/script")
def edit_script(source_id: int, payload: ClipLineEdit, db: DB, user: Editor) -> ClipScriptOut:
    _, job = _script_job(db, user, source_id)
    if (job.id != payload.job_id or job.status != "ready" or job.result["revision"] != payload.revision
            or payload.index >= len(job.result["lines"])):
        raise HTTPException(409, "口播稿已更新，请重新读取")
    # Retain the machine result. Creative edits never enter the recognition inputs.
    lines = list(job.result["lines"])
    lines[payload.index] = {**lines[payload.index], "edit": payload.text}
    result = {**job.result, "revision": payload.revision + 1, "lines": lines}
    changed = db.execute(update(ClipJob).where(
        ClipJob.id == job.id, ClipJob.status == "ready",
        ClipJob.result["revision"].as_integer() == payload.revision,
    ).values(result=result).execution_options(synchronize_session=False))
    if not changed.rowcount:
        raise HTTPException(409, "口播稿已更新，请重新读取")
    db.commit()
    db.refresh(job)
    return _script_out(job)


def _related_groups(db: Session, user: User, source: ClipSource):
    # Match only the latest job of other visible sources of this product.
    latest = select(func.max(ClipJob.id)).join(ClipSource).where(
        ClipSource.brand_id == source.brand_id, ClipSource.spu_id == source.spu_id,
        ClipJob.kind == "recommend", ClipJob.source_id != source.id,
    ).group_by(ClipJob.source_id)
    rows = apply_brand_scope(
        select(ClipSource, ClipRevision, ClipJob)
        .join(ClipRevision, and_(ClipRevision.source_id == ClipSource.id,
                                ClipRevision.version == ClipSource.version))
        .join(ClipJob, ClipJob.source_id == ClipSource.id)
        .where(ClipJob.id.in_(latest), ClipJob.status == "ready", ClipSource.deleted_at.is_(None))
        .order_by(ClipSource.id), ClipSource.brand_id, user, source.brand_id, db,
    )
    for other, current, job in db.execute(rows):
        for group, label, span in originals.classify(db, other, current, job)[1]:
            if not label or label.category != "exclude":
                yield group, ClipGroupMatch(
                    source_id=other.id, original_name=other.original_name,
                    first_shot=span.first_shot, last_shot=span.last_shot,
                )


@router.get("/sources/{source_id}/recommendations")
def recommendations(source_id: int, db: DB, user: Reader) -> ClipGroupsOut:
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    job = originals.latest_group_job(db, source.id)
    takes, groups, specials = originals.classify(db, source, revision, job)
    out = _recommendations(db, user, source, revision, job, groups)
    out.editable = settings.CLIP_LAB_DEV
    out.sections = specials
    out.one_takes = [ClipShotRange(**t.model_dump()) for t in takes]
    # Visual demonstrations do not depend on speech, but cannot straddle a recommendation.
    barriers = {f for g in out.groups if g.category != "exclude" for f in (g.start_frame, g.end_frame)}
    barriers.update(f for t in (*takes, *specials) for f in (t.start_frame, t.end_frame))
    out.actions = [
        (ClipActionSequence if g.get("parts") else ClipShotRange).model_validate(g)
        for g in material_groups(source, revision, barriers)
    ]
    return out


def _recommendations(db, user, source, revision, job, groups) -> ClipGroupsOut:
    if not settings.CLIP_RECOMMENDATIONS:
        return ClipGroupsOut(version=source.version, status="disabled")
    if not source.stream_info["has_audio"] or source.stream_info["duration_ms"] < MIN_SECONDS * 1000:
        reason = "原片没有音轨" if not source.stream_info["has_audio"] else f"成片短于 {MIN_SECONDS} 秒"
        return ClipGroupsOut(version=source.version, status="skipped", message=reason)
    out = ClipGroupsOut(version=source.version, status=job.status if job else "missing",
                        editable=settings.CLIP_LAB_DEV)
    if not job:
        return out
    out.progress, out.message = job.progress, job.error
    if job.status != "ready":
        return out
    out.stale = db.get(ClipRevision, job.revision_id).cuts != revision.cuts
    others = list(_related_groups(db, user, source)) if groups else []
    for g, label, span in groups:
        if label and label.category == "exclude" and not out.editable:
            continue
        out.groups.append(ClipGroupOut(
            **g, first_shot=span.first_shot, last_shot=span.last_shot,
            category=label.category if label else None, person=label.person if label else None,
            matches=[ref for other, ref in others if reused(g, other)],
        ))
    if not out.groups:
        out.message = "未检测到足够人声" if not job.result["speech"] else "未发现符合条件的推荐段"
    return out


def _group_edit(db: Session, user: User, source_id: int, version: int):
    if not settings.CLIP_RECOMMENDATIONS or not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "当前未启用开发标注")
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.version != version:
        raise HTTPException(409, "切点已更新，请刷新后再操作")
    return source, revision, originals.latest_group_job(db, source_id)


@router.post("/sources/{source_id}/recommendations")
def regroup(source_id: int, payload: ClipExportIn, user: Editor, db: DB) -> ClipGroupsOut:
    source, revision, job = _group_edit(db, user, source_id, payload.version)
    if not source.stream_info["has_audio"] or source.stream_info["duration_ms"] < MIN_SECONDS * 1000:
        raise HTTPException(409, "当前成片不适合声纹分组")
    if not job or job.status not in ("queued", "processing"):
        db.add(ClipJob(source_id=source.id, kind="recommend", revision_id=revision.id,
                       created_by=user.id))
        db.commit()
    return recommendations(source_id, db, user)


@router.patch("/sources/{source_id}/recommendations/label")
def label_group(source_id: int, payload: ClipGroupLabelIn, user: Editor, db: DB) -> ClipGroupsOut:
    source, revision, job = _group_edit(db, user, source_id, payload.version)
    start, end = payload.start_frame, payload.end_frame
    indices = originals.indices(source, revision)
    if (not job or job.status != "ready" or start not in indices or end not in indices
            or not any((g["start_frame"], g["end_frame"]) == (start, end) for g in job.result["groups"])):
        raise HTTPException(409, "推荐段已变化，请刷新后再标注")
    label = db.scalar(select(ClipGroupLabel).where(
        ClipGroupLabel.source_id == source_id, ClipGroupLabel.start_frame == start,
        ClipGroupLabel.end_frame == end,
    ))
    if label and label.category == "one_take":
        raise HTTPException(409, "请先取消一镜到底标注")
    if payload.category:
        if label is None:
            label = ClipGroupLabel(source_id=source_id, start_frame=start, end_frame=end)
            db.add(label)
        label.category = payload.category
        label.person = (payload.person or "").strip() or None if payload.category != "exclude" else None
        label.revision_id, label.created_by = revision.id, user.id
    elif label:
        db.delete(label)
    originals.enqueue(db, source, revision)
    db.commit()
    return recommendations(source_id, db, user)


@router.patch("/sources/{source_id}/one-take")
def label_one_take(source_id: int, payload: ClipOneTakeIn, user: Editor, db: DB) -> ClipGroupsOut:
    if not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "当前未启用开发标注")
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    a, b = payload.start_frame, payload.end_frame
    at = originals.indices(source, revision)
    if source.version != payload.version or a not in at or at.get(b) != at[a] + 1:
        raise HTTPException(409, "请按当前版本的单个完整镜头标注")
    label = db.scalar(select(ClipGroupLabel).filter_by(source_id=source_id, start_frame=a, end_frame=b))
    if label and label.category not in ("one_take", "not_take"):
        raise HTTPException(409, "已有推荐标注，请先核对分组")
    if payload.enabled and label:
        label.category = "one_take"
    elif payload.enabled:
        if any(item.start_frame < b and item.end_frame > a for item in originals.ranges(db, source, revision)):
            raise HTTPException(409, "镜头位于推荐段内，请先核对分组")
        db.add(ClipGroupLabel(source_id=source_id, start_frame=a, end_frame=b, category="one_take",
                              revision_id=revision.id, created_by=user.id))
    elif label:
        label.category = "not_take"
    elif any(t.kind == "one_take" and t.start_frame == a and t.end_frame == b
             for t in originals.ranges(db, source, revision)):
        db.add(ClipGroupLabel(source_id=source_id, start_frame=a, end_frame=b, category="not_take",
                              revision_id=revision.id, created_by=user.id))
    originals.enqueue(db, source, revision)
    db.commit()
    return recommendations(source_id, db, user)


@router.get("/sources/{source_id}/portrait-replacements/{version}/{shot}")
def portrait_replacements(source_id: int, version: int, shot: int, user: Editor, db: DB,
                          keep_others: bool = True) -> ClipPortraitChoices:
    """Developer preview only. Reading candidates never exports or counts a placement."""
    if not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "当前未启用开发标注")
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.deleted_at is not None:
        raise HTTPException(404, "成片不存在或无权访问")
    if source.version != version:
        raise HTTPException(409, "成片切点已更新，请重新选择镜头")
    try:
        current = clip_portraits.portraits(db, source, revision)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        raise HTTPException(409, "成片原料索引不可用") from exc
    target = next((u for u in current if u.first_shot <= shot <= u.last_shot), None)
    if target is None:
        raise HTTPException(404, "该镜头没有对应的爆款美好妆造单元")
    used = [u for u in current if u is not target] if keep_others else []
    pool = current.copy()
    rows = _sources(db, user, source.brand_id).where(
        ClipSource.spu_id == source.spu_id, ClipSource.id != source_id, ClipSource.deleted_at.is_(None),
        ClipJob.status == "ready",
    )
    for other, _, rev, *_ in db.execute(rows):
        try:
            pool.extend(clip_portraits.portraits(db, other, rev))
        except (OSError, ValueError, KeyError, IndexError):
            continue
    return clip_portraits.choices(target, pool, used=used)


@router.get("/sources/{source_id}/originals")
def original_library(source_id: int, user: Reader, db: DB) -> list[ClipOriginalItem]:
    source = _one(db, user, source_id, ready=True)[0]
    stmt = _sources(db, user, source.brand_id).where(
        ClipSource.spu_id == source.spu_id, ClipSource.deleted_at.is_(None), ClipJob.status == "ready",
    ).order_by(ClipSource.id)
    results = []
    for row in db.execute(stmt):
        other, _, revision = row[:3]
        segments = originals.ranges(db, other, revision)
        if not segments:
            continue
        try:
            times = read_times(other.work_key) + [other.stream_info["duration_ms"]]
        except (OSError, ValueError, KeyError):
            continue
        for item in segments:
            results.append(ClipOriginalItem(
                **item.model_dump(), source_id=other.id, version=other.version,
                original_name=other.original_name, has_audio=other.stream_info["has_audio"],
                duration_ms=round(times[item.end_frame] - times[item.start_frame]),
                ready=originals.available(other, item),
            ))
    return results


def _original(db, user, source_id, version, start, end):
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.version != version:
        raise HTTPException(409, "成片切点已更新，请重新打开整段素材")
    item = next((s for s in originals.ranges(db, source, revision)
                 if (s.start_frame, s.end_frame) == (start, end)), None)
    if not item:
        raise HTTPException(404, "未找到对应的完整原片段")
    if not originals.available(source, item):
        raise HTTPException(409, "原片段尚未就绪，请稍后重试")
    return source, item


@router.get("/sources/{source_id}/originals/{version}/{start}/{end}")
def original_file(source_id: int, version: int, start: int, end: int, user: Exporter, db: DB) -> FileResponse:
    source, item = _original(db, user, source_id, version, start, end)
    return FileResponse(originals.asset_path(source, item), media_type="video/mp4", headers=PRIVATE_MEDIA)


@router.post("/sources/{source_id}/originals/replace")
def replace_original(source_id: int, payload: ClipReplacementIn, user: Exporter, db: DB) -> FileResponse:
    source, target = _original(db, user, source_id, payload.version, payload.start_frame, payload.end_frame)
    donor, candidate = _original(db, user, payload.candidate_id, payload.candidate_version,
                                 payload.candidate_start, payload.candidate_end)
    if ((source.brand_id, source.spu_id, target.kind) != (donor.brand_id, donor.spu_id, candidate.kind)
            or source.id == donor.id):
        raise HTTPException(409, "请选择同商品其他成片中的同类型素材")
    root = media_path("Cache/replacements")
    root.mkdir(parents=True, exist_ok=True)
    tmp = TemporaryDirectory(dir=root)
    path = Path(tmp.name) / "replacement.mp4"
    try:
        originals.render_replacement(source, target, donor, candidate, path)
        return FileResponse(path, media_type="video/mp4", headers=PRIVATE_MEDIA,
                            background=BackgroundTask(tmp.cleanup))
    except (OSError, RuntimeError) as exc:
        tmp.cleanup()
        raise HTTPException(409, "整段替换导出失败，请检查原片文件和本机处理日志") from exc


def _export_out(job: ClipJob) -> ClipExportOut:
    return ClipExportOut(id=job.id, status=job.status, progress=job.progress, error=job.error)


@router.post("/sources/{source_id}/exports")
def start_export(source_id: int, payload: ClipExportIn, db: DB, user: Exporter) -> ClipExportOut:
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.version != payload.version:
        raise HTTPException(409, "切点版本已变更，请刷新后再导出")
    # A saved revision is immutable. Reopening it can resume an in-flight
    # export or download the existing ZIP without encoding a second copy.
    previous = db.scalar(select(ClipJob).where(
        ClipJob.source_id == source_id, ClipJob.revision_id == revision.id,
        ClipJob.kind == "export", ClipJob.created_by == user.id,
    ).order_by(ClipJob.id.desc()).limit(1))
    if previous and (previous.status in ("queued", "processing") or (
        previous.status == "ready" and previous.result and media_path(previous.result["archive"]).is_file()
    )):
        return _export_out(previous)
    job = ClipJob(source_id=source_id, revision_id=revision.id, created_by=user.id, kind="export")
    db.add(job)
    db.commit()
    return _export_out(job)


def _get_export(db: Session, user: User, job_id: int) -> ClipJob:
    job = db.get(ClipJob, job_id)
    if not job or job.kind != "export":
        raise HTTPException(404, "导出任务不存在")
    _one(db, user, job.source_id)
    return job


@router.get("/exports/{job_id}")
def export_status(job_id: int, db: DB, user: Exporter) -> ClipExportOut:
    return _export_out(_get_export(db, user, job_id))


@router.get("/exports/{job_id}/download")
def download_export(job_id: int, db: DB, user: Exporter) -> FileResponse:
    job = _get_export(db, user, job_id)
    if job.status != "ready":
        raise HTTPException(409, "导出尚未完成")
    path = media_path(job.result["archive"])
    if not path.is_file():
        raise HTTPException(404, "导出文件已清理，请重新导出")
    return FileResponse(path, media_type="application/zip", filename=f"clips-{job.id}.zip",
                        headers=PRIVATE_MEDIA)


Service = Literal["ark", "mediakit"]


def _require_clean() -> None:
    if not settings.CLIP_CLEAN:
        raise HTTPException(404, "未启用去字幕")


def _key_admin(user: Reader) -> User:
    _require_clean()
    if not is_super_admin(user):
        raise HTTPException(403, "仅超级管理员可以管理本机密钥")
    return user


KeyAdmin = Annotated[User, Depends(_key_admin)]


@router.get("/volcengine/keys/{service}")
def volc_key_status(service: Service, db: DB, user: KeyAdmin) -> VolcKeyStatus:
    return VolcKeyStatus(**volc.status(db, service))


@router.put("/volcengine/keys/{service}")
def save_volc_key(service: Service, db: DB, user: KeyAdmin, payload: VolcKeyIn | None = None) -> VolcKeyStatus:
    try:
        value = payload.key.get_secret_value() if payload else None
        return VolcKeyStatus(**volc.verify(db, service, user.id, value))
    except volc.CloudError as exc:
        raise HTTPException(400, str(exc)) from None


@router.delete("/volcengine/keys/{service}")
def clear_volc_key(service: Service, db: DB, user: KeyAdmin) -> VolcKeyStatus:
    volc.forget(db, service, user.id)
    return VolcKeyStatus(configured=False)


def _cloud_jobs(db, revision, *, lock=False):
    query = select(ClipJob).where(
        ClipJob.source_id == revision.source_id, ClipJob.kind == "mediakit",
        ClipJob.revision_id == revision.id,
    ).order_by(ClipJob.id.desc())
    return db.scalars(query.with_for_update() if lock else query).all()


def _cloud_out(job):
    data = job.result if isinstance(job.result, dict) else {}
    state = _export_out(job)
    if state.status == "ready":
        try:
            volc.output_directory(data)
        except volc.CloudError as exc:
            resume = "shot" in data and bool(data.get("task_id") and data.get("token"))
            return ClipCloudJob(id=job.id, status="failed", progress=0, error=str(exc),
                                shot=data.get("shot") if type(data.get("shot")) is int else None,
                                count=0, resume=resume, blocked=not resume)
    return ClipCloudJob(**state.model_dump(), shot=data.get("shot"), timing=data.get("timing"),
                        count=data.get("count", 0), resume=bool(data.get("task_id")) and state.status != "ready")


def _trial_path(source: ClipSource, name: str):
    return media_path(f"CleanTrials/{source.id}/v{source.version}/{name}")


def _clean_trial(source: ClipSource, revision: ClipRevision) -> ClipCleanTrial | None:
    # A trial covers a single saved shot. It must never replace a complete clean job.
    if not settings.CLIP_CLEAN or not settings.CLIP_LAB_DEV:
        return None
    try:
        data = json.loads(_trial_path(source, "report.json").read_bytes())
        trial = ClipCleanTrial.model_validate({**data, "reference": None}) if isinstance(data, dict) else None
        if trial is None:
            return None
        info = source.stream_info or {}
        bounds = [0, *revision.cuts, info.get("frame_count")]
        if (data.get("source_id") != source.id or data.get("version") != revision.version
                or data.get("source_sha256") != source.content_sha256
                or trial.fps != info.get("fps") or trial.height > info.get("height", 0)
                or bounds[trial.shot-1:trial.shot+1] != [trial.start_frame, trial.end_frame]):
            return None
        path = _trial_path(source, "shot.mp4")
        if not path.is_file() or not path.stat().st_size:
            return None
        return trial
    except (OSError, ValueError):
        return None


def _trial_reference(db: Session, source: ClipSource, trial: ClipCleanTrial) -> ClipCloudJob | None:
    """Use a completed single-shot reference only if both original frame boundaries match."""
    rows = db.execute(select(ClipJob, ClipRevision.cuts).join(
        ClipRevision, ClipRevision.id == ClipJob.revision_id,
    ).where(ClipJob.source_id == source.id, ClipRevision.source_id == source.id,
            ClipJob.kind == "mediakit", ClipJob.status == "ready").order_by(ClipJob.id.desc()))
    for job, cuts in rows:
        if not isinstance(job.result, dict) or job.result.get("shot") != trial.shot:
            continue
        bounds = [0, *cuts, source.stream_info["frame_count"]]
        if bounds[trial.shot-1:trial.shot+1] == [trial.start_frame, trial.end_frame]:
            cloud = _cloud_out(job)
            if cloud.status == "ready":
                return cloud
    return None


@router.get("/sources/{source_id}/clean")
def clean_status(source_id: int, db: DB, user: Reader) -> ClipCleanOut:
    _require_clean()
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    trial = _clean_trial(source, revision)
    if trial:
        trial.reference = _trial_reference(db, source, trial)
    return ClipCleanOut(version=revision.version, originals=originals.ranges(db, source, revision),
                        configured=volc.status(db, "mediakit")["configured"],
                        trial=trial, jobs=[_cloud_out(j) for j in _cloud_jobs(db, revision)])


@router.get("/sources/{source_id}/clean/trial/{version}/shot")
def clean_trial_video(source_id: int, version: int, db: DB, user: Reader) -> FileResponse:
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.version != version or _clean_trial(source, revision) is None:
        raise HTTPException(404, "当前切点版本没有对应的试片")
    return FileResponse(_trial_path(source, "shot.mp4"), media_type="video/mp4", headers=PRIVATE_MEDIA)


@router.post("/sources/{source_id}/clean")
def start_clean(source_id: int, payload: ClipCloudIn, db: DB, user: Exporter) -> ClipCloudJob:
    _require_clean()
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if source.version != payload.version:
        raise HTTPException(409, "切点版本已变更，请刷新后再生成")
    if payload.shot is not None and payload.shot > len(revision.cuts)+1:
        raise HTTPException(400, "镜头序号超出范围")
    if not volc.status(db, "mediakit")["configured"]:
        raise HTTPException(409, "请先配置 AI MediaKit 密钥")
    # A write lock also serializes SQLite, where FOR UPDATE is ignored.
    locked = db.execute(update(ClipSource).where(
        ClipSource.id == source_id, ClipSource.version == payload.version, ClipSource.deleted_at.is_(None),
    ).values(version=payload.version, updated_at=ClipSource.updated_at))
    if not locked.rowcount:
        raise HTTPException(409, "切点版本已变更，请刷新后再生成")
    group_job = originals.latest_group_job(db, source.id)
    if group_job and group_job.status in ("queued", "processing"):
        raise HTTPException(409, "推荐分组尚未完成，请在分组完成后重试")
    keep = originals.ranges(db, source, revision)
    if payload.shot and any(s.first_shot <= payload.shot <= s.last_shot for s in keep):
        raise HTTPException(409, "保留整段原字幕与原声，无需去字幕")
    protected = [] if payload.shot else [[s.start_frame, s.end_frame] for s in keep]
    if sum(b-a for a, b in protected) >= source.stream_info["frame_count"]:
        raise HTTPException(409, "全部镜头都保留原片，无需去字幕")
    jobs = _cloud_jobs(db, revision, lock=True)
    if any(not isinstance(j.result, dict) or "shot" not in j.result for j in jobs):
        raise HTTPException(409, "有去字幕任务缺少范围记录，请先核对原任务，避免重复扣费")
    job = next((j for j in jobs if j.result["shot"] == payload.shot), None)
    if job and job.result.get("protected", []) != protected:
        raise HTTPException(409, "原任务与当前保留范围不同，已停止重复提交")
    if job is None:
        job = ClipJob(source_id=source_id, kind="mediakit", revision_id=revision.id, created_by=user.id,
                      result={"token": uuid4().hex, "shot": payload.shot, "protected": protected})
        db.add(job)
    elif job.status == "ready":
        existing = _cloud_out(job)
        if existing.blocked:
            raise HTTPException(409, existing.error)
        if existing.resume:
            job.status, job.progress, job.error = "queued", 0, None
    elif job.status == "failed":
        # Preserve the idempotency token and the remote task ID across network failures.
        job.status, job.progress, job.error = "queued", 0, None
    db.commit()
    return _cloud_out(job)


def _clean_file(db, user, job_id, name, *, full_only=False):
    job = db.get(ClipJob, job_id)
    if not settings.CLIP_CLEAN or not job or job.kind != "mediakit":
        raise HTTPException(404, "去字幕任务不存在")
    source = _one(db, user, job.source_id, ready=True)[0]
    if job.status != "ready":
        raise HTTPException(409, "去字幕尚未完成")
    try:
        folder = volc.output_directory(job.result)
    except volc.CloudError as exc:
        raise HTTPException(409, str(exc)) from None
    if job.result.get("shot") is not None:
        if full_only or name == "clips.zip":
            raise HTTPException(404, "单镜请使用 MP4 预览或下载")
        name = "clean.mp4"
    path = folder / name
    if not path.is_file():
        raise HTTPException(404, "去字幕文件不存在，请重试")
    return path, source.work_key


@router.get("/clean/{job_id}/preview")
def clean_preview(job_id: int, db: DB, user: Reader) -> FileResponse:
    return FileResponse(_clean_file(db, user, job_id, "preview.mp4")[0],
                        media_type="video/mp4", headers=PRIVATE_MEDIA)


@router.get("/clean/{job_id}/frames/{n}")
def clean_frame(job_id: int, n: int, db: DB, user: Reader) -> Response:
    from app.services.clip_clean import frame_jpeg

    path, work = _clean_file(db, user, job_id, "clean.mp4", full_only=True)
    db.commit()
    try:
        data = frame_jpeg(path, read_times(work), n)
    except IndexError as exc:
        raise HTTPException(400, "帧号超出范围") from exc
    except (RuntimeError, OSError) as exc:
        raise HTTPException(409, "无法解码去字幕帧") from exc
    return Response(data, media_type="image/jpeg", headers={**PRIVATE_MEDIA, "X-Frame-Index": str(n)})


@router.get("/clean/{job_id}/download")
def clean_download(job_id: int, db: DB, user: Exporter, full: bool = False) -> FileResponse:
    filename = "clean.mp4" if full else "clips.zip"
    return FileResponse(_clean_file(db, user, job_id, filename)[0],
                        media_type="video/mp4" if full else "application/zip",
                        filename=f"clean-{job_id}-{filename}", headers=PRIVATE_MEDIA)
