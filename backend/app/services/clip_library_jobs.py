"""Independent local ingestion. Never submit, resume or change upstream jobs."""
from __future__ import annotations

import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from pathlib import Path

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from app import database
from app.config import settings
from app.models import (
    ClipGroupLabel, ClipJob, ClipLibraryImport as Import, ClipLibraryMedia,
    ClipRevision, ClipSource, utcnow_naive,
)
from app.services import clip_actions, clip_engine, clip_library, clip_material_ingest, clip_originals
from app.services.clip_lab_storage import media_path
from app.services.clip_library_media import SHOT_JOB, checked_piece, clean_files, clean_root, clock, shot_file, stamp

log = logging.getLogger(__name__)
LEASE = timedelta(seconds=60)


def schedule(db, source, revision):
    """A cut revision supersedes any work still running for this upload."""
    db.execute(update(Import).where(Import.source_id == source.id,
               Import.status.in_(("queued", "processing", "partial", "failed")))
               .values(status="superseded", lease_until=None))
    db.add(Import(source_id=source.id, revision_id=revision.id, fingerprint="pending"))


def _stamp(path):
    try:
        return stamp(path)
    except OSError:
        return None


def _clean_stamps(job, source, revision):
    try:
        root = media_path(clean_root(job, source, revision))
    except (OSError, ValueError):
        return None
    files = [_stamp(root / "clean.mp4")]
    if job.result.get("shot") is None:
        files.append(_stamp(root / "manifest.json"))
        files.extend(_stamp(root / "clips" / f"clip_{n:08d}.mp4")
                     for n in range(1, len(revision.cuts) + 2))
    return files


def _inputs(db, source, revision):
    current = source.version == revision.version
    ranges = clip_originals.ranges(db, source, revision)
    protection = [(r.start_frame, r.end_frame) for r in ranges]
    if not current:
        latest = db.scalar(select(ClipRevision).filter_by(source_id=source.id, version=source.version))
        protection.extend((r.start_frame, r.end_frame) for r in clip_originals.ranges(db, source, latest))
    labels = {(r.start_frame, r.end_frame): r.person for r in db.scalars(
        select(ClipGroupLabel).where(ClipGroupLabel.source_id == source.id).order_by(ClipGroupLabel.id))}
    jobs = list(db.scalars(select(ClipJob).filter_by(
        source_id=source.id, revision_id=revision.id, status="ready").where(
        ClipJob.kind.in_(("mediakit", SHOT_JOB))).order_by(ClipJob.id)))
    # Legacy confirmations used to hide clean files whenever the revision ID
    # changed, even with identical physical cuts. Reconcile once per prior job.
    prior = []
    if current and ranges and source.destination == "legacy":
        prior = list(db.scalars(select(ClipJob.id).where(
            ClipJob.source_id == source.id, ClipJob.revision_id != revision.id,
            ClipJob.status == "ready", ClipJob.kind == SHOT_JOB).order_by(ClipJob.id)))
    originals = ranges if current else []
    files = [(_stamp(clip_originals.asset_path(source, r)), r.kind) for r in originals]
    fingerprint = hashlib.sha256(repr((
        "catalog-v1", source.version, revision.id, protection, labels, files, *prior,
        [(j.id, j.updated_at, _clean_stamps(j, source, revision)) for j in jobs],
        _stamp(media_path(source.work_key) / "index.json"),
        _stamp(clip_actions.examples_path(source.brand_id, source.spu_id)),
        _stamp(media_path(source.work_key) / clip_actions.MANIFEST),
    )).encode()).hexdigest()
    return fingerprint, originals, protection, labels, jobs


def discover():
    """Bounded to revisions with local media, or previously indexed ranges needing retirement."""
    with database.SessionLocal() as db:
        ready = select(ClipJob.revision_id).where(
            ClipJob.kind.in_(("mediakit", SHOT_JOB)), ClipJob.status == "ready", ClipJob.revision_id.is_not(None))
        pairs = db.execute(select(ClipSource, ClipRevision).join(
            ClipRevision, ClipRevision.source_id == ClipSource.id).where(
            ClipSource.deleted_at.is_(None), ClipSource.work_key.is_not(None),
            ClipSource.destination != "benchmark",
            or_(ClipSource.destination != "material", ClipRevision.version == ClipSource.version),
            or_(ClipRevision.version == ClipSource.version, ClipRevision.id.in_(ready),
                ClipRevision.id.in_(select(Import.revision_id)))
        ).order_by(ClipSource.id, ClipRevision.version)).all()
        previous = {r.revision_id: r for r in db.scalars(select(Import))}
        for source, revision in pairs:
            record = previous.get(revision.id)
            try:
                fingerprint, originals, protection, _, jobs = _inputs(db, source, revision)
            except (KeyError, TypeError, ValueError, OSError, AttributeError):
                log.exception("无法读取成片 %s 的入库来源", source.id)
                continue
            if record and (record.status == "processing" or record.fingerprint == fingerprint):
                continue
            if source.destination != "material" and not originals and not record:
                # Ignore historical trials on a shot now protected by a whole-original label.
                bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
                def skipped(job):
                    if job.kind == SHOT_JOB:
                        return False
                    shot = job.result.get("shot") if isinstance(job.result, dict) else None
                    return type(shot) is int and 1 <= shot < len(bounds) and any(
                        a <= bounds[shot-1] and bounds[shot] <= b for a, b in protection)
                if all(skipped(j) for j in jobs):
                    continue
            if record:
                db.execute(update(Import).where(Import.id == record.id, Import.status != "processing")
                           .values(fingerprint=fingerprint, status="queued", progress=0, errors=[]))
            else:
                db.add(Import(source_id=source.id, revision_id=revision.id, fingerprint=fingerprint))
        try:
            db.commit()
        except IntegrityError:
            # A second scanner created a row first. Reconcile any remaining work next scan.
            db.rollback()


def _claim():
    now = utcnow_naive()
    available = or_(Import.status == "queued",
                    (Import.status == "processing") & (Import.lease_until < now))
    with database.SessionLocal.begin() as db:
        row = db.execute(select(Import.id, Import.attempt).where(available).order_by(Import.id).limit(1)).first()
        if row and db.execute(update(Import).where(
                Import.id == row.id, Import.attempt == row.attempt, available).values(
                status="processing", attempt=row.attempt + 1, lease_until=now + LEASE, progress=5)).rowcount:
            return row.id, row.attempt + 1


def _owned(key, attempt):
    return update(Import).where(Import.id == key, Import.attempt == attempt, Import.status == "processing")


def _prepare(claim, progress):
    with database.SessionLocal() as db:
        task = db.get(Import, claim[0])
        source = db.get(ClipSource, task.source_id)
        revision = db.get(ClipRevision, task.revision_id)
        if not source or source.deleted_at or not revision or source.id != revision.source_id:
            raise ValueError("来源或切点不可用")
        if source.destination == "benchmark" or (source.destination == "material" and source.version != revision.version):
            raise ValueError("原料导入版本已变更")
        fingerprint, originals, protection, labels, jobs = _inputs(db, source, revision)
        known = {m.storage_key: (m.start_frame, m.end_frame, m.stamp) for m in db.scalars(
            select(ClipLibraryMedia).where(ClipLibraryMedia.source_id == source.id))}
        db.expunge_all()
    info = clip_engine._load_index(media_path(source.work_key))
    times = clock(info)
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    if (len(times) != bounds[-1]+1 or info["has_audio"] != source.stream_info["has_audio"]
            or any(b <= a for a, b in zip(bounds, bounds[1:]))
            or any(b <= a for a, b in zip(times, times[1:]))):
        raise ValueError("帧索引与成片不符")
    errors, pieces, retained = [], [], {}
    if source.destination == "material" or (source.destination == "legacy" and source.version == revision.version
                                            and originals):
        units = clip_library.entries(source, revision, originals, labels, [], {}, [], timeline=True)
        legacy = source.destination == "legacy"
        if legacy:
            units = [u for u in units if any(r.kind == "kol" and r.first_shot <= u.first <= r.last_shot
                                            for r in originals)]
        prepared = clip_material_ingest.prepare(claim, source, revision, info, times, bounds, units, progress,
                                                errors, reuse_only=legacy)
        with database.SessionLocal() as db:
            fingerprint, current, _, current_labels, refreshed = _inputs(db, source, revision)
            jobs = refreshed if legacy else prepared
            db.expunge_all()
            if current != originals or current_labels != labels:
                raise ValueError("镜头组已更新，等待重新入库")
    start = progress[0]
    root = Path(settings.CLIP_MEDIA_ROOT).resolve()
    total = len(originals) + len(jobs)
    for i, item in enumerate(originals, 1):
        try:
            path = clip_originals.asset_path(source, item)
            if path.parent != root / "OriginalSegments" / str(source.brand_id) / str(source.spu_id) / str(source.id):
                raise ValueError("原片段目录不符")
            retained[item.start_frame] = checked_piece(path.relative_to(root).as_posix(), item.start_frame,
                item.end_frame, None, times, info["has_audio"], known)
        except (OSError, ValueError, clip_engine.ClipEngineError):
            errors.append(f"第 {item.first_shot}～{item.last_shot} 镜原片段缺失或音画校验失败")
        progress[0] = start + (90 - start) * i // total
    editions = []
    for i, job in enumerate(jobs, len(originals) + 1):
        try:
            if job.kind == SHOT_JOB:
                if source.version == revision.version:
                    editions.append(shot_file(job, source, revision, bounds, times, known))
            else:
                pieces.extend(clean_files(job, source, revision, bounds, times, protection, known, errors))
        except (OSError, ValueError, KeyError, TypeError, clip_engine.ClipEngineError) as exc:
            reason = str(exc) if type(exc) is ValueError else "成品文件或清单校验失败"
            errors.append(f"任务 {job.id} · {reason}")
        progress[0] = start + (90 - start) * i // total
    if source.destination == "material":
        pieces.extend(editions)
    items = clip_library.entries(source, revision, originals, labels, pieces, retained, errors,
                                 editions=editions)
    return fingerprint, source, revision, times, items, errors


def _finish(claim, prepared):
    fingerprint, source, revision, times, items, errors = prepared
    with database.SessionLocal.begin() as db:
        if not db.execute(_owned(*claim).values(lease_until=None)).rowcount:
            return
        latest = db.get(ClipSource, source.id)
        if not latest or latest.deleted_at or (latest.destination == "material" and latest.version != revision.version):
            raise ValueError("成片已归档")
        if fingerprint != _inputs(db, latest, revision)[0]:
            db.execute(_owned(*claim).values(status="queued", progress=0))
            return
        if errors and not items and source.destination == "material":
            count = 0
        else:
            count = clip_library.publish(db, source, revision, times, items)
        status = ("partial" if count else "failed") if errors else "ready"
        db.execute(_owned(*claim).values(status=status, progress=100, errors=errors,
                                         fingerprint=fingerprint, count=count))


def process_one():
    claim = _claim()
    if not claim:
        return False
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            progress = [5]
            future = pool.submit(_prepare, claim, progress)
            while not wait([future], timeout=5).done:
                with database.SessionLocal.begin() as db:
                    db.execute(_owned(*claim).values(lease_until=utcnow_naive() + LEASE, progress=progress[0]))
            prepared = future.result()
        for retry in range(3):
            try:
                _finish(claim, prepared)
                break
            except (IntegrityError, OperationalError):
                if retry == 2:
                    raise
    except clip_material_ingest.YieldToWorker:
        with database.SessionLocal.begin() as db:
            db.execute(_owned(*claim).values(status="queued", lease_until=None, progress=progress[0]))
    except Exception as exc:
        log.exception("原料入库任务 %s 失败", claim[0])
        error = str(exc) if type(exc) is ValueError else "入库失败，请检查帧索引、媒体文件和本机处理日志"
        with database.SessionLocal.begin() as db:
            db.execute(_owned(*claim).values(status="failed", errors=[error[:200]], progress=0, lease_until=None))
    return True
