"""Precheck is stateless. Local uploads never enter the shared clip library."""
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError
from starlette.background import BackgroundTask

from app.api.deps import assert_not_pure_viewer
from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Reader
from app.api.v1.clip_remix import _file
from app.core.rbac import user_has_permissions
from app.models.clip_studio import ClipOutput
from app.services import clip_engine, clip_precheck, precheck_render

router = APIRouter(prefix="/clip-lab/precheck", tags=["预审修复"])
_slots = BoundedSemaphore(2)


@contextmanager
def processing():
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "预审任务繁忙，请稍后再试")
    try:
        yield
    except ValidationError:
        raise HTTPException(422, "修复清单格式有误，请核对字幕和时间范围") from None
    except (ValueError, clip_engine.ClipEngineError) as exc:
        raise HTTPException(422, str(exc)) from None
    except OSError:
        raise HTTPException(503, "无法读写预审文件，请检查本机存储空间") from None
    finally:
        _slots.release()


def copy_upload(upload, target, limit):
    if not upload.size or upload.size > limit * 1024 * 1024:
        raise HTTPException(413, f"文件为空或超过 {limit} MB")
    with target.open("xb") as f:
        copyfileobj(upload.file, f, length=1024 * 1024)
    return target


def source_for(user, db, output_id, video, folder):
    if (output_id is None) == (video is None):
        raise HTTPException(422, "请选择一条成片或上传一个视频")
    if output_id is not None:
        # _file enforces brand, product, deletion and file stamp checks each time.
        if not db.get(ClipOutput, output_id):
            raise HTTPException(404, "找不到该裂变成片")
        return _file(db, user, output_id, "movie.mp4")[0]
    assert_not_pure_viewer(user)
    if not any(user_has_permissions(user, (p,)) for p in ("clip_lab:import", "clip_lab:export")):
        raise HTTPException(403, "无本地视频处理权限")
    return copy_upload(video, folder / "source.mp4", 512)


@router.post("/analyze")
def analyze(user: Reader, db: DB, output_id: int | None = Form(None, gt=0),
            video: UploadFile | None = File(None)):
    with processing(), TemporaryDirectory(prefix="precheck-") as tmp:
        folder = Path(tmp)
        source = source_for(user, db, output_id, video, folder)
        return clip_precheck.analyze(source, folder)


@router.post("/render")
def render(user: Exporter, db: DB, plan: str = Form(..., max_length=64000),
           output_id: int | None = Form(None, gt=0), video: UploadFile | None = File(None),
           recordings: list[UploadFile] = File(default=[])):
    assert_not_pure_viewer(user)
    with processing():
        edits = precheck_render.edits.validate_json(plan)
        if len(recordings) > 12 or sum(r.size or 0 for r in recordings) > 32 * 1024 * 1024:
            raise HTTPException(413, "替换录音总计不能超过 12 段、32 MB")
        tmp = TemporaryDirectory(prefix="repair-")
        try:
            folder = Path(tmp.name)
            source = source_for(user, db, output_id, video, folder)
            takes = [copy_upload(r, folder / f"take-{i}.audio", 32) for i, r in enumerate(recordings)]
            output = precheck_render.render(source, folder, edits, takes)
            return FileResponse(output, media_type="video/mp4", headers=PRIVATE_MEDIA,
                                filename="repaired.mp4", background=BackgroundTask(tmp.cleanup))
        except Exception:
            tmp.cleanup()
            raise
