"""Single-consumer video queue. Run from backend with python -m app.clip_worker."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import time
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app import database
from app.config import settings
from app.models import ClipJob, ClipRevision, ClipSource, utcnow_naive
from app.models.clip_studio import ClipOutput
from app.services import clip_originals
from app.services.clip_actions import material_groups
from app.services.clip_groups import MIN_SECONDS
from app.services.clip_lab_storage import media_path, purge_abandoned_uploads, read_times
from app.services.clip_thumbnails import ensure_thumbnails

logger = logging.getLogger(__name__)
LEASE = timedelta(seconds=45)
SUPPORTED_JOBS = ("analyze", "export", "recommend", "script", "mediakit", "originals", "remix")


def _auto_group(db, source: ClipSource, revision: ClipRevision) -> None:
    info = source.stream_info or {}
    if (settings.CLIP_RECOMMENDATIONS and info.get("has_audio")
            and info["duration_ms"] >= MIN_SECONDS * 1000):
        db.add(ClipJob(source_id=source.id, kind="recommend", revision_id=revision.id,
                       created_by=source.created_by))


def backfill_groups() -> None:
    """Start once for existing sources. Failed jobs need an explicit retry."""
    if not settings.CLIP_RECOMMENDATIONS:
        return
    with database.SessionLocal.begin() as db:
        missing = select(ClipSource, ClipRevision).join(ClipRevision, (
            (ClipRevision.source_id == ClipSource.id) & (ClipRevision.version == ClipSource.version)
        )).where(ClipSource.work_key.is_not(None), ClipSource.deleted_at.is_(None),
                 ~select(ClipJob.id).where(ClipJob.source_id == ClipSource.id,
                                           ClipJob.kind == "recommend").exists())
        for source, revision in db.execute(missing):
            _auto_group(db, source, revision)


def backfill_scripts() -> None:
    """One script per original. Changing the shot boundaries never invalidates dialogue."""
    if not settings.CLIP_SCRIPTS:
        return
    with database.SessionLocal.begin() as db:
        missing = select(ClipSource.id, ClipSource.created_by).where(
            ClipSource.work_key.is_not(None), ClipSource.deleted_at.is_(None),
            ~select(ClipJob.id).where(ClipJob.source_id == ClipSource.id, ClipJob.kind == "script").exists(),
        )
        for sid, creator in db.execute(missing):
            db.add(ClipJob(source_id=sid, kind="script", created_by=creator))


def _thumbnail_backlog():
    """One source per idle turn. Release the database before starting FFmpeg."""
    with database.SessionLocal() as db:
        rows = db.execute(select(ClipSource.work_key, ClipRevision.cuts).join(ClipRevision, (
            (ClipRevision.source_id == ClipSource.id) & (ClipRevision.version == ClipSource.version)
        )).where(ClipSource.work_key.is_not(None), ClipSource.deleted_at.is_(None))
            .order_by(ClipSource.id.desc())).all()
    for key, cuts in rows:
        ensure_thumbnails(media_path(key), cuts)
        yield True


class _RemixTurns:
    """Only the order of users is local to the single consumer. Jobs stay in SQL."""

    def __init__(self):
        self.waiting: list[int] = []
        self.last: int | None = None

    def order(self, heads: dict[int, int]) -> list[int]:
        # Keep existing waiters ahead of newcomers. Add the previous runner
        # last, so a new user arriving during a long render gets a turn.
        order = [user for user in self.waiting if user in heads]
        known = set(order)
        order.extend(user for user in heads if user not in known and user != self.last)
        if self.last in heads:
            order.append(self.last)
        return order

    def claimed(self, order: list[int]) -> None:
        self.last, self.waiting = order[0], order[1:]

    def reset(self) -> None:
        self.waiting.clear()
        self.last = None


_turns = _RemixTurns()


def _claim() -> tuple[int, int] | None:
    """Claim in a short conditional update. A restarted worker can reclaim an expired lease."""
    now = utcnow_naive()
    available = or_(
        ClipJob.status == "queued",
        (ClipJob.status == "processing") & (ClipJob.lease_until < now),
    )
    with database.SessionLocal() as db:
        pending = (select(ClipJob.id, ClipJob.attempt, ClipJob.kind).where(available, ClipJob.kind.in_(SUPPORTED_JOBS))
                   .order_by(ClipJob.kind == "mediakit", ClipJob.kind.in_(("recommend", "script")), ClipJob.id))
        row = db.execute(pending.limit(1)).first()
        order = []
        if row is None:
            _turns.reset()
            return None
        if row.kind == "remix":
            free = shutil.disk_usage(settings.CLIP_MEDIA_ROOT).free
            fits = ~ClipJob.id.in_(select(ClipOutput.job_id).where(ClipOutput.estimate > free))
            # One runnable head per creator, across all batches and originals.
            # Exclude oversized jobs before grouping, retaining their reservations.
            first = func.min(ClipJob.id)
            heads = dict(db.execute(select(ClipJob.created_by, first).where(
                available, ClipJob.kind == "remix", fits
            ).group_by(ClipJob.created_by).order_by(first)).all())
            if row.id not in heads.values():
                # A blocked first job must not move a later remix ahead of
                # the next eligible analysis/export job.
                row = db.execute(pending.where(fits).limit(1)).first()
            if heads and row and row.kind == "remix":
                order = _turns.order(heads)
                chosen = heads[order[0]]
                if chosen != row.id:
                    row = db.execute(pending.where(ClipJob.id == chosen)).first()
        if row is None:
            return None
        job_id, attempt = row.id, row.attempt
        result = db.execute(
            update(ClipJob)
            .where(ClipJob.id == job_id, available, ClipJob.attempt == attempt)
            .values(status="processing", attempt=attempt + 1, lease_until=now + LEASE,
                    progress=10, error=None)
        )
        db.commit()
        if result.rowcount and order:
            _turns.claimed(order)
        return (job_id, attempt + 1) if result.rowcount else None


def _owned(job_id: int, attempt: int):
    return update(ClipJob).where(
        ClipJob.id == job_id, ClipJob.status == "processing", ClipJob.attempt == attempt
    )


def _heartbeat(job_id: int, attempt: int, progress: int | None = None) -> None:
    """Publish completed stages in a short transaction, separate from the decoder."""
    stmt = _owned(job_id, attempt).values(lease_until=utcnow_naive() + LEASE)
    if progress is not None:
        stmt = stmt.values(progress=progress)
    try:
        with database.SessionLocal() as db:
            db.execute(stmt)
            db.commit()
    except SQLAlchemyError:
        # A temporary write lock need not derail encoding. Publication still checks ownership.
        logger.warning("视频任务 %s 更新进度失败", job_id, exc_info=True)


def _package(
    source: ClipSource, revision: ClipRevision, job_id: int, progress: Callable[[int], None],
) -> dict:
    from app.services.clip_engine import export_clips

    if not source.work_key or not source.stream_info:
        raise ValueError("该成片尚未完成分析")
    times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    spans = list(zip(bounds, bounds[1:]))
    count = sum(end - start > 3 for start, end in spans)
    if count == 0:
        raise ValueError("全部片段均不超过 3 帧，暂无可导出的镜头")

    key = f"Exports/{job_id}/{uuid4().hex}.zip"
    dest = media_path(key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as directory:
        tmp = Path(directory)
        files = export_clips(
            media_path(source.storage_key), media_path(source.work_key), revision.cuts, tmp,
            progress=progress,
        )
        if len(files) != count:
            raise ValueError("导出数量与保存的镜头区间不符")
        parts = iter(files)
        segments = []
        archive = tmp / "clips.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as result:
            for ordinal, (start, end) in enumerate(spans, 1):
                keep = end - start > 3
                name = f"clip_{ordinal:08d}.mp4" if keep else None
                if keep:
                    result.write(next(parts), name)
                segments.append({
                    "index": ordinal,
                    "start_frame": start, "end_frame": end,
                    "start_ms": times[start], "end_ms": times[end],
                    "file": name, "excluded": not keep,
                    "reason": None if keep else "short_fragment_1_to_3_frames",
                })
            manifest = {
                "original_name": source.original_name, "source_id": source.id,
                "version": revision.version, "revision_kind": revision.kind,
                "range_convention": "[start_frame, end_frame)", "frame_origin": 0,
                "has_audio": source.stream_info["has_audio"], "cuts": revision.cuts,
                "segments": segments,
            }
            result.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.replace(dest)
    return {"archive": key, "count": count}


def _execute(job_id: int, attempt: int) -> dict:
    def progress(value: int) -> None:
        _heartbeat(job_id, attempt, value)

    with database.SessionLocal() as db:
        job = db.get(ClipJob, job_id)
        source = db.get(ClipSource, job.source_id)
        if source is None:
            raise ValueError("找不到该成片")
        revision = db.get(ClipRevision, job.revision_id) if job.revision_id else None
        if job.kind == "mediakit" and revision and not job.result.get("task_id"):
            keep = clip_originals.ranges(db, source, revision)
            shot = job.result["shot"]
            if (any(s.first_shot <= shot <= s.last_shot for s in keep) if shot else
                    job.result.get("protected", []) != [[s.start_frame, s.end_frame] for s in keep]):
                raise ValueError("原片保留范围已变化，未上传视频")
        db.expunge_all()

    if job.kind == "remix":
        from app.services.clip_remix_media import process

        return process(job_id, progress)

    if job.kind == "originals":
        return clip_originals.publish(source, revision, job.result, progress)

    if job.kind == "mediakit":
        from app.services.clip_volcengine import output_directory, process

        if (not source.work_key or source.deleted_at is not None or revision is None
                or revision.source_id != source.id):
            raise ValueError("找不到去字幕对应的成片或切点版本")

        def checkpoint(data: dict) -> None:
            with database.SessionLocal.begin() as db:
                if not db.execute(_owned(job_id, attempt).values(result=data)).rowcount:
                    raise RuntimeError("任务已由其他进程接管")

        output = process(source, revision, job.result, progress, checkpoint)
        output_directory(output)
        if output["shot"] != job.result["shot"] or output["count"] != (
            1 if job.result["shot"] is not None else len(revision.cuts) + 1
        ):
            raise RuntimeError("火山引擎结果范围与原任务不一致，请核对任务记录")
        return output

    if job.kind == "script":
        from app.services.clip_script import analyze as transcribe

        if not source.work_key or source.deleted_at is not None:
            raise ValueError("找不到口播稿对应的成片")
        times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
        terms = media_path(f"ScriptExamples/{source.brand_id}/{source.spu_id}/terms.json")
        return transcribe(media_path(source.work_key), times, source.stream_info["has_audio"], progress, terms)

    if job.kind == "recommend":
        from app.services.clip_groups import analyze as group

        if not source.work_key or revision is None or revision.source_id != source.id:
            raise ValueError("找不到推荐段对应的切点版本")
        times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
        return group(media_path(source.work_key) / "preview.mp4", revision.cuts, times, progress)

    if job.kind == "export":
        if revision is None or revision.source_id != source.id:
            raise ValueError("找不到要导出的切点版本")
        return _package(source, revision, job_id, progress)

    if job.kind != "analyze":
        raise ValueError("未知的视频任务类型")
    from app.services.clip_engine import analyze

    work_key = f"FrameIndexes/{source.id}/{uuid4().hex}"
    work = media_path(work_key)
    work.mkdir(parents=True)
    info = analyze(media_path(source.storage_key), work, progress=progress)
    if len(read_times(work_key)) != info["frame_count"]:
        raise ValueError("原片帧索引不完整")
    if not all((work / name).is_file() for name in ("cover.jpg", "preview.mp4")):
        raise ValueError("原片预览文件生成失败")
    progress(95)
    ensure_thumbnails(work, info["cuts"])
    return {"work_key": work_key, "info": info}


def _publish(job_id: int, attempt: int, result: dict) -> None:
    with database.SessionLocal() as db:
        published = db.execute(
            _owned(job_id, attempt).values(status="ready", progress=100, lease_until=None)
        )
        if not published.rowcount:
            return
        job = db.get(ClipJob, job_id)
        if job.kind == "analyze":
            source = db.get(ClipSource, job.source_id)
            info = result["info"]
            source.work_key = result["work_key"]
            source.stream_info = {k: v for k, v in info.items() if k != "cuts"}
            source.version = 1
            revision = ClipRevision(source_id=source.id, version=1, kind="original",
                                    cuts=info["cuts"], created_by=job.created_by)
            db.add(revision)
            db.flush()
            _auto_group(db, source, revision)
            # Visual sections may be present on silent or short videos too.
            clip_originals.enqueue(db, source, revision)
            if source.destination == "material":
                from app.services.clip_library_jobs import schedule
                schedule(db, source, revision)
            if settings.CLIP_SCRIPTS:
                db.add(ClipJob(source_id=source.id, kind="script", created_by=job.created_by))
            # Uploads to MediaKit require an explicit request for a specific scope.
        else:
            job.result = result
            if job.kind == "remix" and result.get("studio"):
                from app.services.clip_outputs import publish
                publish(db, job)
            if job.kind == "recommend":
                source = db.get(ClipSource, job.source_id)
                if source and source.deleted_at is None:
                    current = db.scalar(select(ClipRevision).where(
                        ClipRevision.source_id == source.id, ClipRevision.version == source.version,
                    ))
                    clip_originals.enqueue(db, source, current)
        db.commit()
        # Index every new source, including silent ones. Later speech boundaries
        # and edited cuts are applied when the review page requests the groups.
        if job.kind == "analyze":
            material_groups(source, revision, set())


def process_one() -> bool:
    claim = _claim()
    if claim is None:
        return False
    job_id, attempt = claim
    try:
        # The foreground loop only refreshes the lease. Exactly one job is processed at a time.
        with ThreadPoolExecutor(max_workers=1) as thread:
            future = thread.submit(_execute, job_id, attempt)
            while not wait([future], timeout=10).done:
                _heartbeat(job_id, attempt)
            _publish(job_id, attempt, future.result())
    except Exception as exc:
        logger.exception("视频任务 %s 处理失败", job_id)
        if isinstance(exc, FileNotFoundError):
            message = "找不到原始媒体或处理程序，请检查媒体目录和 FFmpeg 配置"
        elif isinstance(exc, OSError):
            message = "媒体文件读写失败，请检查权限和可用空间"
        elif isinstance(exc, (RuntimeError, ValueError)):
            message = str(exc)[:480]
        else:
            message = "视频处理失败，请检查处理进程日志后重试"
        with database.SessionLocal() as db:
            failed = db.execute(_owned(job_id, attempt).values(status="failed", error=message, lease_until=None))
            if failed.rowcount:
                db.execute(update(ClipOutput).where(ClipOutput.job_id == job_id).values(reservation=None))
            db.commit()
    return True


def _watch_launcher(pipe: int, stopping: threading.Event) -> None:
    # A Windows venv launcher can outlive its parent. EOF survives both a
    # graceful site shutdown and a crash, unlike terminating the launcher PID.
    try:
        os.read(pipe, 1)
    finally:
        stopping.set()


def main() -> None:
    from app.services import clip_library_jobs

    logging.basicConfig(level=logging.INFO)
    stopping = threading.Event()
    if "--local" in sys.argv:
        threading.Thread(target=_watch_launcher, args=(sys.stdin.fileno(), stopping), daemon=True).start()
    cleanup_at = 0.0
    library_at = 0.0
    logger.info("启动本机视频处理进程")
    backfill_groups()
    backfill_scripts()
    with database.SessionLocal.begin() as db:
        clip_originals.backfill(db)
    thumbnails = _thumbnail_backlog()
    while not stopping.is_set():
        try:
            if time.monotonic() >= cleanup_at:
                with database.SessionLocal() as db:
                    purge_abandoned_uploads(db)
                cleanup_at = time.monotonic() + 3600
            if time.monotonic() >= library_at:
                library_at = time.monotonic() + 12
                try:
                    clip_library_jobs.discover()
                except Exception:
                    logger.exception("原料库扫描失败，稍后重试")
            if not process_one() and not clip_library_jobs.process_one() and not next(thumbnails, False):
                stopping.wait(0.6)
        except SQLAlchemyError:
            logger.exception("无法读取视频任务队列")
            stopping.wait(3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
