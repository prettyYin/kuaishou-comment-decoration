"""Local clip workflow, scoped to the active brand and product on every request."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from app.api.deps import (
    DEMO_BRAND_CODE, apply_brand_scope, assert_brand_access, assert_not_pure_viewer,
    get_db, is_super_admin, require_permissions,
)
from app.config import settings
from app.models import (
    Brand, BrandSpu, ClipGroupLabel, ClipJob, ClipRevision, ClipSource, ClipUpload, User, utcnow_naive,
)
from app.schemas.clip_lab import (
    ClipBatch, ClipCreator, ClipCutsIn, ClipDetail, ClipExportIn, ClipExportOut, ClipFilters, ClipList, ClipSourceOut,
    ClipGroupLabelIn, ClipGroupMatch, ClipGroupOut, ClipGroupsOut, ClipShotRange,
    ClipCleanOut, ClipCleanTrial, ClipCloudIn, ClipCloudJob, ClipLineEdit, ClipScriptOut, ClipStatus,
    ClipUploaded, ClipUploadIn, ClipUploadOut, VolcKeyIn, VolcKeyStatus,
)
from app.services import clip_volcengine as volc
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
    visible = _sources(db, user)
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
    stmt = _sources(db, user, brand_id)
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
        script_enabled=settings.CLIP_SCRIPTS, clean_enabled=settings.CLIP_CLEAN,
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
def save_cuts(source_id: int, payload: ClipCutsIn, db: DB, user: Editor) -> ClipDetail:
    if not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "当前未启用开发标注")
    source = _one(db, user, source_id, ready=True)[0]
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
    db.add(ClipRevision(
        source_id=source_id, version=payload.version + 1, created_by=user.id,
        kind="confirmed" if payload.confirm else "draft", cuts=payload.cuts,
    ))
    db.commit()
    return detail(source_id, db, user)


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


def _group_job(db: Session, source_id: int):
    return db.scalar(select(ClipJob).where(
        ClipJob.source_id == source_id, ClipJob.kind == "recommend",
    ).order_by(ClipJob.id.desc()).limit(1))


def _shot_indices(source: ClipSource, revision: ClipRevision) -> dict[int, int]:
    return {frame: i for i, frame in enumerate([0, *revision.cuts, source.stream_info["frame_count"]])}


def _related_groups(db: Session, user: User, source: ClipSource):
    # Match only the latest job of other visible sources of this product.
    latest = select(func.max(ClipJob.id)).join(ClipSource).where(
        ClipSource.brand_id == source.brand_id, ClipSource.spu_id == source.spu_id,
        ClipJob.kind == "recommend", ClipJob.source_id != source.id,
    ).group_by(ClipJob.source_id)
    rows = apply_brand_scope(
        select(ClipSource, ClipRevision, ClipJob.result)
        .join(ClipRevision, and_(ClipRevision.source_id == ClipSource.id,
                                ClipRevision.version == ClipSource.version))
        .join(ClipJob, ClipJob.source_id == ClipSource.id)
        .where(ClipJob.id.in_(latest), ClipJob.status == "ready", ClipSource.deleted_at.is_(None))
        .order_by(ClipSource.id), ClipSource.brand_id, user, source.brand_id, db,
    )
    for other, current, result in db.execute(rows):
        indices = _shot_indices(other, current)
        for group in result["groups"]:
            start, end = group["start_frame"], group["end_frame"]
            if start in indices and end in indices:
                yield group, ClipGroupMatch(
                    source_id=other.id, original_name=other.original_name,
                    first_shot=indices[start] + 1, last_shot=indices[end],
                )


@router.get("/sources/{source_id}/recommendations")
def recommendations(source_id: int, db: DB, user: Reader) -> ClipGroupsOut:
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    out = _recommendations(db, user, source, revision)
    # Visual demonstrations do not depend on speech, but cannot straddle a recommendation.
    barriers = {f for g in out.groups if g.category != "exclude" for f in (g.start_frame, g.end_frame)}
    out.actions = [ClipShotRange.model_validate(g) for g in material_groups(source, revision, barriers)]
    return out


def _recommendations(db: Session, user: User, source: ClipSource, revision: ClipRevision) -> ClipGroupsOut:
    if not settings.CLIP_RECOMMENDATIONS:
        return ClipGroupsOut(version=source.version, status="disabled")
    if not source.stream_info["has_audio"] or source.stream_info["duration_ms"] < MIN_SECONDS * 1000:
        reason = "原片没有音轨" if not source.stream_info["has_audio"] else f"成片短于 {MIN_SECONDS} 秒"
        return ClipGroupsOut(version=source.version, status="skipped", message=reason)
    job = _group_job(db, source.id)
    out = ClipGroupsOut(version=source.version, status=job.status if job else "missing",
                        editable=settings.CLIP_LAB_DEV)
    if not job:
        return out
    out.progress, out.message = job.progress, job.error
    if job.status != "ready":
        return out
    # A label is tied to exact frames. Never shift it to a neighbouring shot.
    indices = _shot_indices(source, revision)
    out.stale = db.get(ClipRevision, job.revision_id).cuts != revision.cuts
    labels = {(r.start_frame, r.end_frame): r for r in db.scalars(
        select(ClipGroupLabel).where(ClipGroupLabel.source_id == source.id)
    )}
    others = list(_related_groups(db, user, source)) if job.result["groups"] else []
    for g in job.result["groups"]:
        start, end = g["start_frame"], g["end_frame"]
        if start not in indices or end not in indices:
            continue
        label = labels.get((start, end))
        if label and label.category == "exclude" and not out.editable:
            continue
        out.groups.append(ClipGroupOut(
            **g, first_shot=indices[start] + 1, last_shot=indices[end],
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
    return source, revision, _group_job(db, source_id)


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
    indices = _shot_indices(source, revision)
    if (not job or job.status != "ready" or start not in indices or end not in indices
            or not any((g["start_frame"], g["end_frame"]) == (start, end) for g in job.result["groups"])):
        raise HTTPException(409, "推荐段已变化，请刷新后再标注")
    label = db.scalar(select(ClipGroupLabel).where(
        ClipGroupLabel.source_id == source_id, ClipGroupLabel.start_frame == start,
        ClipGroupLabel.end_frame == end,
    ))
    if payload.category:
        if label is None:
            label = ClipGroupLabel(source_id=source_id, start_frame=start, end_frame=end)
            db.add(label)
        label.category = payload.category
        label.person = (payload.person or "").strip() or None if payload.category != "exclude" else None
        label.revision_id, label.created_by = revision.id, user.id
    elif label:
        db.delete(label)
    db.commit()
    return recommendations(source_id, db, user)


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
        trial = ClipCleanTrial.model_validate(data)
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


@router.get("/sources/{source_id}/clean")
def clean_status(source_id: int, db: DB, user: Reader) -> ClipCleanOut:
    _require_clean()
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    return ClipCleanOut(version=revision.version, configured=volc.status(db, "mediakit")["configured"],
                        trial=_clean_trial(source, revision), jobs=[_cloud_out(j) for j in _cloud_jobs(db, revision)])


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
    jobs = _cloud_jobs(db, revision, lock=True)
    if any(not isinstance(j.result, dict) or "shot" not in j.result for j in jobs):
        raise HTTPException(409, "有去字幕任务缺少范围记录，请先核对原任务，避免重复扣费")
    job = next((j for j in jobs if j.result["shot"] == payload.shot), None)
    if job is None:
        job = ClipJob(source_id=source_id, kind="mediakit", revision_id=revision.id, created_by=user.id,
                      result={"token": uuid4().hex, "shot": payload.shot})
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
