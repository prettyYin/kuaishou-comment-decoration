"""Keep source filenames as metadata only. All paths below the media root are server assigned."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ClipJob, ClipSource, ClipUpload, utcnow_naive
from app.schemas.clip_lab import ClipUploaded, ClipUploadOut

CHUNK_SIZE = 4 * 1024 * 1024
logger = logging.getLogger(__name__)


def media_path(relative: str) -> Path:
    root = Path(settings.CLIP_MEDIA_ROOT).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("无效媒体路径")
    return path


def read_times(work_key: str) -> list[float]:
    with (media_path(work_key) / "index.json").open(encoding="utf-8") as file:
        return json.load(file)["frame_times_ms"]


def _upload_dir(upload: ClipUpload) -> Path:
    return media_path(f"Cache/uploads/{upload.upload_key}")


def _parts_count(upload: ClipUpload) -> int:
    return (upload.size_bytes + CHUNK_SIZE - 1) // CHUNK_SIZE


def describe_upload(upload: ClipUpload) -> ClipUploadOut:
    if upload.source_id:
        received = list(range(_parts_count(upload)))
    else:
        received = sorted(
            int(p.stem) for p in _upload_dir(upload).glob("*.part") if p.stem.isdecimal()
        )
    return ClipUploadOut(upload_id=upload.id, chunk_size=CHUNK_SIZE, received=received)


def write_part(upload: ClipUpload, part: int, file: UploadFile) -> None:
    if upload.source_id is not None:
        raise HTTPException(409, "上传已经完成")
    if not 0 <= part < _parts_count(upload):
        raise HTTPException(400, "分块序号越界")
    expected = min(CHUNK_SIZE, upload.size_bytes - part * CHUNK_SIZE)
    data = file.file.read(expected + 1)
    if len(data) != expected:
        raise HTTPException(400, f"分块长度不符，应为 {expected} 字节")
    folder = _upload_dir(upload)
    dest = folder / f"{part}.part"
    tmp = folder / f"{uuid4().hex}.tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        try:
            # Publish complete bytes atomically. A retransmission cannot change an existing part.
            if os.name == "nt":
                tmp.rename(dest)  # Windows raises FileExistsError, including on exFAT.
            else:
                os.link(tmp, dest)
        except FileExistsError:
            if dest.read_bytes() != data:
                raise HTTPException(409, "分块内容与已上传的数据不一致，请重新选择原文件")
    except OSError as exc:
        raise HTTPException(507, "分块写入失败，请检查媒体目录权限和可用空间") from exc
    finally:
        tmp.unlink(missing_ok=True)


def clear_parts(upload: ClipUpload, *, expired: bool = False) -> None:
    folder = _upload_dir(upload)
    try:
        if folder.is_dir():
            for path in folder.glob("*.part"):
                if path.stem.isdecimal():
                    path.unlink(missing_ok=True)
            if expired:
                for path in folder.glob("*.tmp"):
                    if len(path.stem) == 32:
                        path.unlink(missing_ok=True)
            folder.rmdir()
    except OSError:
        logger.warning("未能清理上传缓存 %s", upload.id, exc_info=True)


def _merge(upload: ClipUpload, target: Path) -> str:
    folder = _upload_dir(upload)
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < upload.size_bytes:
        raise HTTPException(507, "没有足够空间合并原片，请释放空间后重试")
    with target.open("xb") as out:
        for n in range(_parts_count(upload)):
            part = folder / f"{n}.part"
            try:
                with part.open("rb") as stream:
                    data = stream.read(CHUNK_SIZE + 1)
            except FileNotFoundError as exc:
                raise HTTPException(409, f"未收到第 {n + 1} 块，请续传") from exc
            if len(data) != min(CHUNK_SIZE, upload.size_bytes - n * CHUNK_SIZE):
                raise HTTPException(409, "分块已损坏，请重新上传")
            digest.update(data)
            out.write(data)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def finish_upload(db: Session, upload: ClipUpload) -> ClipUploaded:
    if upload.source_id is not None:
        return ClipUploaded(source_id=upload.source_id, duplicate=upload.duplicate)
    # Only a complete, checked file can move from upload cache into Originals.
    key = f"Originals/{upload.brand_id}/{upload.spu_id}/{uuid4().hex}.video"
    target = media_path(key)
    staged = _upload_dir(upload) / f"{uuid4().hex}.tmp"
    db.commit()  # No database locks while streaming potentially large files.
    try:
        sha = _merge(upload, staged)
        existing = select(ClipSource).where(ClipSource.spu_id == upload.spu_id,
            ClipSource.content_sha256 == sha, ClipSource.destination.in_(
                ("benchmark", "legacy") if upload.destination == "benchmark" else ("material",)))
        source = db.scalar(existing)
        duplicate = source is not None
        if not source:
            source = ClipSource(
                destination=upload.destination,
                brand_id=upload.brand_id,
                spu_id=upload.spu_id,
                original_name=upload.original_name,
                content_sha256=sha,
                storage_key=key,
                size_bytes=upload.size_bytes,
                created_by=upload.created_by,
            )
            db.add(source)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                source = db.scalar(existing)
                if source is None:
                    raise HTTPException(409, "原片已归档，请先恢复历史成片")
                duplicate = True
            else:
                db.add(ClipJob(source_id=source.id, kind="analyze", created_by=upload.created_by))

        if duplicate and source.removed_at is not None:
            source.removed_at = None
        updated = db.execute(
            update(ClipUpload)
            .where(ClipUpload.id == upload.id, ClipUpload.source_id.is_(None))
            .values(source_id=source.id, duplicate=duplicate)
        )
        if not updated.rowcount:
            db.rollback()
            db.refresh(upload)
            if upload.source_id is None:
                raise HTTPException(409, "上传状态已变更，请重新查询")
            return ClipUploaded(source_id=upload.source_id, duplicate=upload.duplicate)
        if duplicate:
            staged.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            staged.rename(target)
        db.commit()
        clear_parts(upload)
        return ClipUploaded(source_id=source.id, duplicate=duplicate)
    except OSError as exc:
        raise HTTPException(507, "原片归档失败，请检查媒体存储路径和可用空间") from exc
    finally:
        staged.unlink(missing_ok=True)


def purge_abandoned_uploads(db: Session) -> None:
    abandoned = list(
        db.scalars(
            select(ClipUpload)
            .where(ClipUpload.expires_at < utcnow_naive(), ClipUpload.source_id.is_(None))
            .limit(100)
        )
    )
    for upload in abandoned:
        clear_parts(upload, expired=True)
        db.delete(upload)
    db.commit()
