"""Scope every read to the original product. Never accept client-supplied media paths."""
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile
import shutil

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask

from app.api.v1.clip_lab import DB, Exporter, PRIVATE_MEDIA, Reader, _one, _sources
from app.api.v1.clip_remix import _checked, _file, _job, _require_script
from app.config import settings
from app.core.rbac import is_admin_or_super
from app.models import ClipJob, ClipSource, utcnow_naive
from app.models.clip_studio import ClipLocks, ClipOutput
from app.schemas.clip_remix import RemixPlan
from app.services import clip_engine, clip_library, clip_outputs as outputs, clip_remix as remix
from app.services.clip_candidates import View
from app.services.clip_combinations import recipe
from app.services.clip_lab_storage import media_path
from app.services.clip_studio import REVIEW, Studio, donor_children, snapshot, with_opening

router = APIRouter(prefix="/clip-lab/studio", tags=["智能裂变"])


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: int | None = None
    trial: bool = False
    target: StrictInt | None = None
    selection: dict[str, tuple[int, int | None]] | None = None
    toggle: int | str | None = None


class Batch(Request):
    version: StrictInt
    confirm_pins: bool = False
    token: str
    count: StrictInt = Field(gt=0)
    # The endpoints of a wider range are always explicit and independently verified.
    interval: tuple[StrictInt, StrictInt] | None = None


class Pin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    key: str | None = None
    remove: bool = False
    job: int | None = None
    confirm: bool = False


class Items(BaseModel):
    ids: list[StrictInt] = Field(min_length=1)


def _commit(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "固定项或生成名额已变化，请刷新后重试") from None


def _locks(db, user, source_id):
    return db.get(ClipLocks, (user.id, source_id))


def _current(db, user, source, data):
    if data.trial and not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "开发对照已关闭")
    locks = _locks(db, user, source.id)
    parent = None
    prior = list(db.scalars(select(ClipOutput.details).where(
        ClipOutput.user_id == user.id, ClipOutput.source_id == source.id,
        ClipOutput.reservation.is_not(None))))
    if data.parent:
        parent = _job(db, user, data.parent)
        out = db.get(ClipOutput, parent.id)
        if not out or parent.status != "ready" or parent.source_id != source.id:
            raise HTTPException(409, "上版成片不可用")
        prior.append(out.details)
        with _checked():
            remix.validate(db, parent, for_iteration=True)
    with _checked():
        try:
            studio = Studio(remix.Inputs(db, source), locks.items if locks else [],
                            [d["pictures"] for d in prior], data.trial, parent,
                            opening_unlocked=bool(locks and locks.opening_unlocked))
        except ValueError as exc:
            if str(exc) == REVIEW:
                raise HTTPException(409, REVIEW) from None
            raise
    return studio, locks.version if locks else 0


def _select(studio, data):
    space = studio.space
    if data.selection is not None:
        wanted = {k: list(v) for k, v in data.selection.items()}
        if data.toggle is not None:
            group = next((g for g in studio.groups if g[0].at == str(data.toggle)), [])
            if len(group) < 2:
                raise HTTPException(409, "此位置已固定或没有可用候选")
            key = str(data.toggle)
            if key in wanted:
                del wanted[key]
            else:
                for p in group[:-1]:
                    choice = space.resolve({**wanted, **recipe([p])})
                    if choice:
                        return choice
                raise HTTPException(409, "同源已达上限，请调整其他位置")
        picks = space.resolve(wanted)
        if not picks:
            raise HTTPException(409, remix.STALE)
        return picks
    if data.target is None and space.capacity:
        target = min(space.capacity)
        if data.parent:
            base = {**studio.base, **recipe(space.fixed)}
            for p in space.fixed:
                if not p.row.replacement:
                    base.pop(p.at, None)
            if selected := space.resolve(base):
                target = min(space.capacity, key=lambda u: abs(u-sum(p.repeat for p in selected)))
    else:
        target = data.target
    if target in space.capacity:
        return next(space.generate(target, studio.base))
    if data.target is not None:
        raise HTTPException(409, "这一档已没有可用组合，请刷新后重选")
    return [group[-1] for group in studio.groups]


def _pins(items):
    return [dict(key=i["key"], name=i["name"], job=i["job"]) for i in items]


def _lock_state(db, source, items, version, unlocked):
    if not unlocked:
        with _checked():
            items = with_opening(remix.movie(db, source), items)
    return dict(version=version, pins=_pins(items), development=settings.CLIP_LAB_DEV)


@router.get("/{source_id}/locks")
def locks(source_id: int, user: Reader, db: DB):
    source = _one(db, user, source_id, ready=True)[0]
    row = _locks(db, user, source_id)
    return _lock_state(db, source, row.items if row else [], row.version if row else 0,
                       bool(row and row.opening_unlocked))


@router.post("/{source_id}/locks")
def pin(source_id: int, data: Pin, user: Reader, db: DB):
    source = _one(db, user, source_id, ready=True)[0]
    old = _locks(db, user, source_id)
    if (old.version if old else 0) != data.version:
        raise HTTPException(409, "固定状态已改变，请刷新后重试")
    items = [i for i in (old.items if old else []) if i["key"] != data.key]
    unlocked = bool(old and old.opening_unlocked)
    if data.remove and (not data.key or data.key.startswith("0-") and "/" not in data.key):
        unlocked = True
    if not data.key:
        if not data.remove or not data.confirm:
            raise HTTPException(409, "请确认全部解绑")
        items = []
    elif not data.remove:
        with _checked():
            studio = Studio(remix.Inputs(db, source), [], [], settings.CLIP_LAB_DEV)
            root, _, sub = data.key.partition("/")
            entry = studio.nodes[root]
            job = _job(db, user, data.job) if data.job else None
            if job:
                if job.status != "ready" or job.source_id != source_id:
                    raise HTTPException(409, "无法固定该版本")
                _, plan = remix.validate(db, job)
                if sub and not any(c["key"] == data.key for row in plan.positions
                                   for c in donor_children(studio.inputs, row)):
                    raise ValueError(REVIEW)
            if sub and not job:
                template = next((t for t in items if t["key"].startswith(root + "/")), None)
                if not template or not template["rows"]:
                    raise ValueError(REVIEW)
                saved = template["rows"][0]
                asset = studio.inputs.assets[saved["asset"]]
                donor = studio.inputs.donor(View(asset, saved["segment"]))
                view = View(asset, saved["segment"])
                cuts = [view.start, *(c for c in donor.revision.cuts if view.start < c < view.end), view.end]
                if not any(sub == f"{a}-{b}" for a, b in zip(cuts, cuts[1:])):
                    raise ValueError(REVIEW)
                item = dict(template, key=data.key)
            else:
                item = snapshot(studio.main, entry, job, sub)
            if not data.confirm and old and any(
                    t["frames"][0] < entry.end and t["frames"][-1] > entry.start
                    and t["job"] != item["job"] for t in old.items):
                raise HTTPException(409, "此位置已固定其他版本，请确认覆盖")
            items.append(item)
    if old:
        saved = db.execute(update(ClipLocks).filter_by(user_id=user.id, source_id=source_id,
                           version=data.version).values(items=items, version=data.version+1, opening_unlocked=unlocked))
        if not saved.rowcount:
            raise HTTPException(409, "固定状态已改变，请刷新后重试")
    else:
        db.add(ClipLocks(user_id=user.id, source_id=source_id, items=items, version=1, opening_unlocked=unlocked))
    state = _lock_state(db, source, items, data.version + 1, unlocked)
    _commit(db)
    return state


@router.post("/{source_id}/plan")
def plan_source(source_id: int, data: Request, user: Reader, db: DB, result: int | None = None):
    source = _one(db, user, source_id, ready=True)[0]
    studio, version = _current(db, user, source, data)
    selected = _select(studio, data)
    with _checked():
        plan = studio.plan(selected)[0]
        view = None
        if result:
            job = _job(db, user, result)
            if job.source_id != source_id or job.status != "ready":
                raise HTTPException(404, "成片不可用")
            view = RemixPlan.model_validate(job.result["plan"])
        tree = studio.tree(view)
    repeat = sum(p.repeat for p in selected)
    cap = studio.space.capacity
    return dict(plan=plan, version=version, pins=_pins(studio.locks.values()), tree=tree, conflict=studio.conflict,
                capacity=list(cap.items()), repeat=repeat, total=studio.total, scale=studio.scale, limits=studio.limits(),
                estimate=outputs.estimate(source, plan), available=outputs.available(db),
                taken=studio.space.taken(selected), excess=studio.space.excess,
                pinned=[p.row.start_frame for p in selected if p.pinned and not p.slot],
                choices=[g[0].row.start_frame for g in studio.groups if len(g) > 1 and not g[0].slot],
                siblings=[g[0].slot for g in studio.groups if len(g) > 1 and g[0].slot])


@router.post("/{source_id}/batches")
def submit(source_id: int, data: Batch, user: Exporter, db: DB):
    source, _, _, brand, product, _ = _one(db, user, source_id, ready=True)
    if source.removed_at and not data.parent:
        raise HTTPException(409, "原片已从原片库删除")
    _require_script(db, source)
    studio, version = _current(db, user, source, data)
    if studio.conflict and not data.confirm_pins:
        raise HTTPException(409, "当前固定与上版画面冲突，请确认后生成")
    first = _select(studio, data)
    space = studio.space
    with _checked():
        plan = studio.plan(first)[0]
    if not plan.replaced or version != data.version or plan.token != data.token or space.taken(first):
        raise HTTPException(409, "方案或固定状态已改变，或组合已使用，请重新匹配")
    target = sum(p.repeat for p in first)
    low, high = data.interval or (target, target)
    if not low <= target <= high or low not in space.capacity or high not in space.capacity:
        raise HTTPException(409, "所选重复度已不可用，请重新选择")
    levels = sorted((x for x in space.capacity if low <= x <= high), key=lambda x: abs(x-target))
    capacity = sum(space.capacity[x] for x in levels)
    if data.count > capacity:
        raise HTTPException(409, f"当前重复度最多可生成 {capacity} 条，请减少数量或确认扩大范围")
    room = outputs.available(db) // outputs.estimate(source, plan)
    if room < data.count:
        raise HTTPException(409, f"可用磁盘空间最多支持 {room} 条，请减少数量或清理空间")
    batch = uuid4().hex
    submitted = datetime.now(outputs.BEIJING).replace(tzinfo=None)
    ids = []
    try:
        if version:
            # Serialize submission with simultaneous changes to this user's locks.
            locked = db.execute(update(ClipLocks).filter_by(user_id=user.id, source_id=source_id,
                                version=version).values(version=version))
            if not locked.rowcount:
                raise HTTPException(409, "固定状态已改变，请刷新后重试")
        for level in levels:
            for picks in space.generate(level, recipe(first)):
                ids.append(outputs.add(db, user, studio, picks, batch, data.parent, submitted, brand, product))
                if len(ids) == data.count:
                    break
            if len(ids) == data.count:
                break
        if len(ids) != data.count:
            raise HTTPException(409, f"当前最多可生成 {len(ids)} 条")
        _commit(db)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "组合已被其他批次占用，请重新匹配") from None
    return dict(batch=batch, ids=ids)


@router.get("/outputs")
def outputs_list(user: Reader, db: DB, mine: bool | None = None, batch: str | None = None,
                 brand_id: int | None = None, spu_id: int | None = None, source_id: int | None = None,
                 job_id: int | None = None):
    admin = is_admin_or_super(user)
    scope = _sources(db, user, brand_id).with_only_columns(ClipSource.id, ClipSource.brand_id,
                                                           ClipSource.spu_id).subquery()
    stmt = (select(ClipOutput, ClipJob.status, ClipJob.progress, ClipJob.error, scope.c.brand_id, scope.c.spu_id)
            .join(ClipJob, ClipJob.id == ClipOutput.job_id).join(scope, scope.c.id == ClipOutput.source_id)
            .where(ClipOutput.deleted_at.is_(None)).order_by(ClipOutput.job_id.desc()))
    if not settings.CLIP_LAB_DEV:
        stmt = stmt.where(ClipOutput.trial.is_(False))
    if mine is True or (mine is None and not admin):
        stmt = stmt.where(ClipOutput.user_id == user.id)
    if batch:
        stmt = stmt.where(ClipOutput.batch == batch)
    if source_id:
        stmt = stmt.where(ClipOutput.source_id == source_id)
    if spu_id:
        stmt = stmt.where(scope.c.spu_id == spu_id)
    if job_id:
        stmt = stmt.where(ClipOutput.job_id == job_id)
    items = []
    free = shutil.disk_usage(settings.CLIP_MEDIA_ROOT).free
    rows = db.execute(stmt).all()
    parents = {out.parent_id for out, *_ in rows if out.parent_id}
    visible_parents = set(db.scalars(select(ClipOutput.job_id).where(
        ClipOutput.job_id.in_(parents), ClipOutput.deleted_at.is_(None),
        ClipOutput.trial.is_(False) if not settings.CLIP_LAB_DEV else True))) if parents else set()
    for out, status, progress, error, brand, product in rows:
        d = out.details
        items.append(dict(id=out.job_id, batch=out.batch, source=out.source_id, parent=out.parent_id,
                          trial=out.trial, name=d["name"], filename=out.filename, author=d["author"],
                          user_id=out.user_id, brand_id=brand, spu_id=product, brand=d["brand"], product=d["product"],
                          time=out.submitted.isoformat(), repeat=d["repeat"]/d["total"],
                          seconds=d.get("seconds", d["total"]/d["scale"]), replaced=d["replaced"], status=status, progress=progress,
                          paused=status == "queued" and free < out.estimate, error=error,
                          parent_available=out.parent_id in visible_parents,
                          mine=out.user_id == user.id, manageable=admin or out.user_id == user.id))
    return dict(items=items, admin=admin)


def _owned(db, user, key):
    job = _job(db, user, key)
    out = db.get(ClipOutput, key)
    if not out or (not is_admin_or_super(user) and user.id != out.user_id):
        raise HTTPException(403, "无权管理该成片")
    return job, out


@router.get("/outputs/{key}/cover")
def cover(key: int, user: Reader, db: DB):
    video, _ = _file(db, user, key, "preview.mp4")
    dest = video.with_name("cover.jpg")
    db.commit()
    if not dest.exists():
        with TemporaryDirectory(dir=video.parent) as temp:
            jpg = Path(temp) / "cover.jpg"
            clip_engine._run([clip_engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(video),
                              "-an", "-vf", "scale=360:360:force_original_aspect_ratio=decrease",
                              "-frames:v", "1", str(jpg)])
            if not dest.exists():
                jpg.replace(dest)
    return FileResponse(dest, media_type="image/jpeg", headers=PRIVATE_MEDIA)


@router.post("/outputs/{key}/cancel")
def cancel(key: int, user: Exporter, db: DB):
    job, out = _owned(db, user, key)
    if not db.execute(update(ClipJob).filter_by(id=job.id, status="queued").values(status="cancelled")).rowcount:
        raise HTTPException(409, "仅可取消尚未开始的任务")
    out.reservation = None
    _commit(db)
    return dict(id=key)


@router.post("/outputs/{key}/retry")
def retry(key: int, user: Exporter, db: DB):
    job, out = _owned(db, user, key)
    with _checked():
        remix.validate(db, job)
    if not db.execute(update(ClipJob).filter_by(id=job.id, status="failed")
                      .values(status="queued", error=None, progress=0)).rowcount:
        raise HTTPException(409, "只有失败项可以重试")
    out.reservation = outputs.reserve(out.user_id, out.source_id, out.details["pictures"])
    _commit(db)
    return dict(id=key)


@router.post("/outputs/delete")
def delete(items: Items, user: Exporter, db: DB):
    files = []
    for key in set(items.ids):
        job, out = _owned(db, user, key)
        if job.status not in ("ready", "failed", "cancelled"):
            raise HTTPException(409, "请先取消排队或等待任务完成")
        if job.status == "ready":
            for name in ("movie.mp4", "preview.mp4", "cover.jpg"):
                path = media_path(job.result["folder"] + "/" + name)
                if path.parent.parent != media_path(f"Remixes/{job.id}") or path.name != name:
                    raise HTTPException(409, "成片位置异常")
                files.append(path)
        out.deleted_at, out.reservation = utcnow_naive(), None
    _commit(db)
    for file in files:
        file.unlink(missing_ok=True)
    return dict(deleted=len(set(items.ids)))


@router.post("/outputs/zip")
def archive(items: Items, user: Exporter, db: DB):
    rows = []
    for key in dict.fromkeys(items.ids):
        path, _ = _file(db, user, key, "movie.mp4")
        out = db.get(ClipOutput, key)
        if not out:
            raise HTTPException(404, "找不到成片")
        rows.append((out, path))
    flat = len({(o.user_id, o.details["brand"], o.details["product"], o.submitted.date()) for o, _ in rows}) == 1
    with NamedTemporaryFile(delete=False, suffix=".zip") as temp:
        dest = Path(temp.name)
    try:
        with ZipFile(dest, "w") as z:
            for out, path in rows:
                d = out.details
                folder = "" if flat else "/".join(clip_library.prefix_for(x) for x in
                         [d["brand"], d["product"], d["author"], out.submitted.date().isoformat()]) + "/"
                z.write(path, folder + out.filename)
        return FileResponse(dest, filename="裂变成片.zip", headers=PRIVATE_MEDIA,
                            background=BackgroundTask(dest.unlink, missing_ok=True))
    except Exception:
        dest.unlink(missing_ok=True)
        raise
