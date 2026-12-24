"""Build verified single-shot files for direct library uploads, entirely locally."""
from __future__ import annotations

import logging
import os
from shutil import copyfile
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from app import database
from app.models import ClipJob, ClipLibraryImport, ClipRevision
from app.services import clip_captions, clip_engine as engine, clip_library, clip_library_media as media
from app.services.clip_lab_storage import media_path

log = logging.getLogger(__name__)


class YieldToWorker(Exception):
    """Continue from already validated shots after a new upload or render."""


def _active(db, claim):
    return db.scalar(select(ClipLibraryImport.id).filter_by(
        id=claim[0], attempt=claim[1], status="processing")) is not None


def _previous(source):
    # An edit usually touches only two adjacent cuts. Reuse files with identical
    # boundaries and sound policy, while still publishing revision-specific jobs.
    cache = {}
    with database.SessionLocal() as db:
        rows = db.execute(select(ClipJob, ClipRevision).join(ClipRevision, ClipRevision.id == ClipJob.revision_id)
                          .where(ClipJob.source_id == source.id, ClipJob.kind == media.SHOT_JOB,
                                 ClipJob.status == "ready").order_by(ClipJob.id))
        for job, rev in rows:
            try:
                record = job.result
                edition = media.shot_edition(job, source, rev, [0, *rev.cuts, source.stream_info["frame_count"]])
                path = media_path(media.clean_root(job, source, rev) + "/clean.mp4")
                if record.get("stamp") == media.stamp(path):
                    key = record["start"], record["end"], edition, record.get("method") == "speech"
                    cache[key] = job, path
            except (OSError, ValueError):
                continue
        db.expunge_all()
    return cache


def _make(source, info, times, a, b, sound, speech, folder, processors):
    path = media_path(source.storage_key)
    output = folder / "shot.mp4"
    painted = None if speech else clip_captions.clean(
        path, a, b, folder / "paint.mp4", *processors, library=True)
    if not painted:
        engine._encode(path, dict(info, has_audio=sound), a, b, output)
        return output, "speech" if speech else "no-overlay"
    silent, index = painted
    # ProPainter emits constant-rate frames. Restore variable PTS where necessary.
    expected = [t - times[a] for t in times[a:b+1]]
    if any(abs(t-ref) > 3 for t, ref in zip(media.clock(index), expected)):
        from app.services.clip_remix_media import _clock_expr
        graph = folder / "pts.txt"
        graph.write_text("settb=AVTB,setpts='" + _clock_expr(expected[:-1]) + "'", encoding="ascii")
        timed = folder / "timed.mp4"
        engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(silent),
                     "-filter_script:v", str(graph), "-fps_mode", "passthrough", "-enc_time_base:v", "1/1000000",
                     "-c:v", "libx264", "-bf", "0", "-crf", "17", str(timed)])
        silent = timed
    if not sound:
        return silent, "propainter"
    first = info["frame_pts"][a]
    stop = info["frame_pts"][b] if b < info["frame_count"] else info["end_pts"]
    engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-copyts", "-i", str(silent),
                 "-i", str(path), "-map", "0:v:0", "-c:v", "copy",
                 *engine._audio_trim(info, first, stop, 1), str(output)])
    return output, "propainter"


def prepare(claim, source, revision, info, times, bounds, units, progress, errors, *, reuse_only=False):
    shots = [unit for unit in units if unit.kind in ("shot", "fragment") and not unit.data.get("retain_section")]
    previous = _previous(source)
    if reuse_only and not any(job.revision_id != revision.id for job, _ in previous.values()):
        return []
    parent = f"Clean/{source.id}/v{revision.version}"
    media_path(parent).mkdir(parents=True, exist_ok=True)
    jobs = []
    with ExitStack() as stack:
        processors = clip_captions.processors(stack, os.getenv("CLIP_OCR_PYTHON") or
                                             "E:/Environment/ocr-venv/Scripts/python.exe")
        for index, unit in enumerate(shots):
            progress[0] = 5 + 65 * index // len(shots)
            n = unit.first
            a, b = bounds[n-1:n+1]
            speech = bool((unit.data.get("profile") or {}).get("speech") or unit.data["category"][0] == "人物讲解")
            edition = "keep_audio" if speech or unit.data["name"] == clip_library.UNKNOWN else "silent"
            sound = edition == "keep_audio" and info["has_audio"]
            cached = previous.get((a, b, edition, speech))
            # A newly classified silent shot can reuse its verified, subtitle-free video.
            muted = previous.get((a, b, "keep_audio", False)) if edition == "silent" and not cached else None
            if reuse_only and not cached:
                continue
            if cached and cached[0].revision_id == revision.id:
                jobs.append(cached[0])
                continue
            with database.SessionLocal() as db:
                if not _active(db, claim):
                    raise ValueError("切点已更新")
                if db.scalar(select(ClipJob.id).where(ClipJob.status == "queued",
                             ClipJob.kind == "analyze").limit(1)):
                    raise YieldToWorker
            root = f"{parent}/{uuid4().hex}"
            target = media_path(root + "/clean.mp4")
            try:
                with TemporaryDirectory(dir=media_path(parent)) as staging:
                    if cached:
                        method = cached[0].result.get("method", "reuse")
                        output = Path(staging) / "shot.mp4"
                        try:
                            os.link(cached[1], output)
                        except OSError:
                            copyfile(cached[1], output)
                    elif muted:
                        output, method = Path(staging) / "shot.mp4", "reuse-silent"
                        engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(muted[1]),
                                     "-map", "0:v:0", "-c:v", "copy", "-an", str(output)])
                    else:
                        output, method = _make(source, info, times, a, b, sound, speech, Path(staging), processors)
                    media.verify(output, times[a:b+1], sound)
                    target.parent.mkdir()
                    output.replace(target)
            except (ValueError, OSError, RuntimeError, engine.ClipEngineError) as exc:
                log.exception("原料视频 %s 第 %s 镜处理失败", source.id, n)
                message = str(exc) if type(exc) is ValueError else "本地画面检查或处理失败"
                errors.append(f"第 {n} 镜 · {message[:120]}")
                continue
            record = dict(schema=1, source_hash=source.content_sha256, shot=n, start=a, end=b,
                          edition=edition, checked=True, stamp=media.stamp(target), root=root, method=method, count=1)
            job = ClipJob(source_id=source.id, created_by=revision.created_by, revision_id=revision.id,
                          kind=media.SHOT_JOB, status="ready", progress=100, result=record)
            with database.SessionLocal.begin() as db:
                if not _active(db, claim):
                    target.unlink(missing_ok=True)
                    raise ValueError("切点已更新")
                db.add(job)
                db.flush()
                db.expunge(job)
            jobs.append(job)
    progress[0] = 70
    return jobs
