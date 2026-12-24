"""The public library projects only finished, authorised assets. No matching evidence or paths."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import aliased

from app.api.deps import DEMO_BRAND_CODE, apply_brand_scope, assert_not_pure_viewer
from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Importer, Reader, _check_removal, can_review
from app.models import (
    Brand, BrandSpu, ClipAsset as Asset, ClipAssetAction as Action, ClipAssetGroup as Group, ClipAssetMember as Member,
    ClipAssetSearchTerm as Term, ClipLibraryImport as Import,
    ClipNameAllocation, ClipRevision, ClipSource, ClipJob, ClipUpload, utcnow_naive,
)
from app.schemas.clip_lab import ClipDelete, ClipPortraitUnit
from app.schemas.clip_library import (
    LibraryCandidates, LibraryDecision, LibraryPlan, LibraryPlanRequest,
    LibraryDetail, LibraryImportItem, LibraryItem, LibraryPage, LibraryRelated, LibraryRetry,
)
from app.services import clip_candidates as candidates, clip_engine, clip_library, clip_library_media, clip_portraits
from app.services.clip_lab_storage import media_path

router = APIRouter(prefix="/clip-lab/assets", tags=["原料库"])


def _scope(db, user, model=Asset, brand_id=None, spu_id=None):
    assert_not_pure_viewer(user)
    stmt = (select(model, ClipSource)
            .join(ClipSource, ClipSource.id == model.source_id)
            .join(Brand, Brand.id == ClipSource.brand_id)
            .join(BrandSpu, and_(BrandSpu.id == ClipSource.spu_id, BrandSpu.brand_id == Brand.id))
            .where(Brand.is_active.is_(True), BrandSpu.is_active.is_(True),
                   Brand.code != DEMO_BRAND_CODE, ClipSource.deleted_at.is_(None)))
    if model is Asset:
        stmt = stmt.where(Asset.spu_id == ClipSource.spu_id, Asset.deleted_at.is_(None))
    if spu_id is not None:
        stmt = stmt.where(ClipSource.spu_id == spu_id)
    return apply_brand_scope(stmt, ClipSource.brand_id, user, brand_id, db)


def _one(db, user, asset_id):
    row = db.execute(_scope(db, user).where(Asset.id == asset_id)).one_or_none()
    if not row:
        raise HTTPException(404, "原料不存在或无权访问")
    return row


def _item(asset, source):
    return LibraryItem(
        id=asset.id, source_id=source.id, created_by=source.created_by,
        original_name=source.original_name, usage_count=asset.usage_count,
        original=asset.original, kind=asset.kind, display_name=asset.display_name,
        category=asset.category, subtype=asset.subtype, person=asset.person,
        duration_ms=asset.duration_ms, first_shot=asset.first_shot, last_shot=asset.last_shot,
        start_frame=asset.start_frame, end_frame=asset.end_frame,
        has_children=asset.kind in ("demo", "part", "kol", "interview", "promo"), portrait=bool(asset.family_key),
        groups=(asset.profile or {}).get("groups", []), has_profile=bool(asset.profile),
        continuous=bool((asset.profile or {}).get("scene")),
    )


def _view(asset, segment):
    if segment is None:
        return candidates.View(asset)
    for view in candidates.segments(asset):
        if view.segment == segment:
            return view
    raise HTTPException(404, "无此可用动作片段")


def _view_item(view, source):
    item = _item(view.asset, source)
    if view.span:
        item.start_frame, item.end_frame = view.start, view.end
        item.segment, item.duration_ms = view.segment, view.duration
        item.display_name = view.span["name"]
    return item


def _in_group(model, category):
    return select(Group.asset_id).where(Group.asset_id == model.id, Group.group_name == category).exists()


def _matches(model, words):
    return and_(*(select(Term.asset_id).where(
        Term.asset_id == model.id, Term.term.contains(word, autoescape=True)
    ).exists() for word in words))


def _words(search):
    words = list(dict.fromkeys(filter(None, re.split(r"[\s,，]+", clip_library.normalized(search)))))
    if len(words) > 12:
        raise HTTPException(400, "一次最多输入 12 个检索词")
    return words


@router.get("")
def browse(user: Reader, db: DB, brand_id: int | None = None, spu_id: int | None = None,
           source_id: int | None = None, search: str = Query("", max_length=160),
           category: str = "", subtype: str = "", page: int = Query(1, ge=1),
           page_size: int = Query(12, ge=1, le=100)) -> LibraryPage:
    stmt = _scope(db, user, brand_id=brand_id, spu_id=spu_id).where(Asset.active.is_(True))
    if source_id is not None:
        stmt = stmt.where(Asset.source_id == source_id)
    words = _words(search)
    if category:
        stmt = stmt.where(_in_group(Asset, category))
    if subtype:
        stmt = stmt.where(Asset.subtype == subtype)
    parent = aliased(Asset)
    # A search lifts an embedded demonstration out of a recommendation. Its own members
    # remain reachable through the result instead of multiplying rows or page counts.
    hidden = select(Member.child_id).join(parent, Member.parent_id == parent.id).where(
        parent.active.is_(True), parent.deleted_at.is_(None), Member.child_id == Asset.id,
        # A retained parent is not a substitute for its separately cleaned members.
        parent.original == Asset.original)
    if words or category or subtype:
        hidden = hidden.where(parent.kind.notin_(("kol", "interview", "promo")))
        if category:
            hidden = hidden.where(_in_group(parent, category))
        if subtype:
            hidden = hidden.where(parent.subtype == subtype)
        if words:
            hidden = hidden.where(_matches(parent, words))
    else:
        # A partial combination can overlap another child of a retained recommendation.
        stmt = stmt.where(or_(Asset.original.is_(False), Asset.kind.in_(("kol", "one_take", "interview", "promo"))))
    stmt = stmt.where(~hidden.exists())
    if words:
        stmt = stmt.where(_matches(Asset, words))
        if len(words) > 1:
            part = aliased(Asset)
            parts = select(Member.child_id).join(part, Member.child_id == part.id).where(
                Member.parent_id == Asset.id, part.kind == "part")
            stmt = stmt.where(or_(~parts.exists(), parts.where(_matches(part, words)).exists()))
    total = db.scalar(select(func.count()).select_from(stmt.with_only_columns(Asset.id).subquery()))
    rows = db.execute(stmt.order_by(Asset.source_id.desc(), Asset.start_frame, Asset.id)
                      .offset((page-1)*page_size).limit(page_size))
    return LibraryPage(items=[_item(*row) for row in rows], total=total)


@router.get("/imports")
def imports(user: Reader, db: DB, brand_id: int | None = None, spu_id: int | None = None,
            page: int = Query(1, ge=1), batch_id: str | None = None) -> list[LibraryImportItem]:
    assert_not_pure_viewer(user)
    # A material upload is visible before the first revision exists. Keep the
    # original historical import records for pre-separation footage.
    stmt = (select(ClipSource, ClipJob, Import)
            .join(Brand, Brand.id == ClipSource.brand_id)
            .join(BrandSpu, and_(BrandSpu.id == ClipSource.spu_id, BrandSpu.brand_id == Brand.id))
            .outerjoin(ClipJob, and_(ClipJob.source_id == ClipSource.id, ClipJob.kind == "analyze"))
            .outerjoin(ClipRevision, and_(ClipRevision.source_id == ClipSource.id,
                                         ClipRevision.version == ClipSource.version))
            .outerjoin(Import, and_(Import.source_id == ClipSource.id,
                                   or_(ClipSource.destination == "legacy", Import.revision_id == ClipRevision.id)))
            .where(Brand.is_active.is_(True), BrandSpu.is_active.is_(True), Brand.code != DEMO_BRAND_CODE,
                   ClipSource.deleted_at.is_(None),
                   or_(and_(ClipSource.destination == "material", ClipJob.id.is_not(None)),
                       and_(ClipSource.destination == "legacy", Import.id.is_not(None)))))
    stmt = apply_brand_scope(stmt, ClipSource.brand_id, user, brand_id, db)
    if spu_id is not None:
        stmt = stmt.where(ClipSource.spu_id == spu_id)
    if batch_id:
        stmt = stmt.where(ClipSource.id.in_(select(ClipUpload.source_id).where(
            ClipUpload.destination == "material", ClipUpload.batch_id == batch_id)))
    stmt = stmt.order_by(func.coalesce(Import.status, ClipJob.status) == "ready",
                         ClipSource.id.desc(), Import.id.desc())
    return [LibraryImportItem(
        id=(r or job).id, source_id=s.id, stage="catalog" if r else "analysis",
        can_review=bool(r and s.destination == "material" and can_review(user, s)),
        status=(r or job).status, progress=(r or job).progress, original_name=s.original_name,
        count=r.count if r else 0, errors=r.errors if r else ([job.error] if job.error else []))
        for s, job, r in db.execute(stmt.offset((page-1)*50).limit(50))]


@router.post("/imports/retry")
def retry(payload: LibraryRetry, user: Importer, db: DB) -> dict[str, int]:
    ids = set(payload.ids)
    rows = db.execute(_scope(db, user, Import).where(Import.id.in_(ids))).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "入库任务不存在或无权访问")
    result = db.execute(update(Import).where(
        Import.id.in_(ids), Import.status.in_(("failed", "partial"))).values(
        status="queued", lease_until=None, progress=0, errors=[]))
    db.commit()
    return {"queued": result.rowcount}


def _pool(db, user, source):
    rows = db.execute(_scope(db, user, Asset, source.brand_id, source.spu_id).where(
        Asset.active.is_(True), Asset.kind.in_(("shot", "part", "demo")))).all()
    return candidates.Pool(a for a, _ in rows), {s.id: s for _, s in rows}


@router.post("/plan")
def plan(payload: LibraryPlanRequest, user: Reader, db: DB) -> LibraryPlan:
    rows = db.execute(_scope(db, user).where(Asset.id.in_(payload.ids), Asset.active.is_(True))).all()
    if len(rows) != len(payload.ids):
        raise HTTPException(404, "原料重复、不存在或无权访问")
    lookup = {a.id: a for a, _ in rows}
    assets = [lookup[i] for i in payload.ids]
    ordered = sorted(assets, key=lambda a: a.start_frame)
    if (len({a.source_id for a in assets}) != 1 or any(a.family_key or a.kind not in ("shot", "part", "demo")
            for a in assets) or any(l.end_frame > r.start_frame for l, r in zip(ordered, ordered[1:]))):
        raise HTTPException(400, "请选择同一成片中互不重叠的普通原料")
    pool, sources = _pool(db, user, rows[0][1])
    choices = candidates.plan(pool, [candidates.View(a) for a in assets])
    decisions = [LibraryDecision(asset_id=a.id, reason=reason,
                 replacement=_view_item(v, sources[v.asset.source_id]) if v else None)
                 for a, (v, reason) in zip(assets, choices)]
    count = sum(d.replacement is not None for d in decisions)
    return LibraryPlan(decisions=decisions, replaced=count,
                       status="ready" if count == len(assets) else "partial" if count else "unchanged")


@router.get("/{asset_id}/candidates")
def replacements(asset_id: int, user: Reader, db: DB, keep_others: bool = True,
                 segment: int | None = None, local: bool | None = None,
                 required: str = "", duration_ms: int | None = None) -> LibraryCandidates:
    asset, source = _one(db, user, asset_id)
    if not asset.active or asset.family_key or asset.kind not in ("shot", "part", "demo"):
        raise HTTPException(409, "该素材不支持普通动作替换")
    if len(required) > 160 or (duration_ms is not None and not 0 < duration_ms <= 3600000):
        raise HTTPException(400, "口播要求或时长无效")
    target = _view(asset, segment)
    pool, sources = _pool(db, user, source)
    local = bool(target.profile.get("scene")) if local is None else local
    matches = pool.find(target, keep=keep_others, local=local, required=_words(required), duration=duration_ms)
    return LibraryCandidates(items=[_view_item(v, sources[v.asset.source_id]) for v in matches.choices],
                             reason=matches.reason, requires=sorted(target.field("requires")))


@router.post("/delete")
def remove_assets(payload: ClipDelete, user: Importer, db: DB):
    ids = set(payload.ids)
    rows = db.execute(_scope(db, user).where(Asset.id.in_(ids), Asset.active.is_(True))).all()
    _check_removal(user, ids, [(source,) for _, source in rows])
    # A running render revalidates its frozen inputs after encoding.
    for result in db.scalars(select(ClipJob.result).where(
            ClipJob.kind == "remix", ClipJob.status.in_(("queued", "processing")))):
        for row in (result or {}).get("plan", {}).get("positions", []):
            v = row.get("replacement")
            if v and (v["asset_id"] in ids or any(e["asset_id"] in ids for e in v.get("edits", {}).values())):
                raise HTTPException(409, "原料正在用于生成成片，请在任务结束后删除")
    changed = db.execute(update(Asset).where(Asset.id.in_(ids), Asset.active.is_(True),
                         Asset.deleted_at.is_(None)).values(deleted_at=utcnow_naive(), deleted_by=user.id, active=False))
    if changed.rowcount != len(ids):
        db.rollback()
        raise HTTPException(409, "原料列表已变化，请刷新重试")
    db.commit()
    return {"deleted": len(ids)}


@router.get("/{asset_id}")
def detail(asset_id: int, user: Reader, db: DB, search: str = Query("", max_length=160),
           segment: int | None = None) -> LibraryDetail:
    asset, source = _one(db, user, asset_id)
    view = _view(asset, segment)
    scoped = _scope(db, user).where(Asset.source_id == source.id)
    members = scoped.join(Member, Member.child_id == Asset.id).where(Member.parent_id == asset.id)
    children = db.execute(members.order_by(Member.position)).all()
    words = _words(search)
    matched = list(db.scalars(members.with_only_columns(Asset.id).where(_matches(Asset, words)))) \
        if children and words else []
    parent = db.execute(scoped.join(Member, Member.parent_id == Asset.id)
                        .where(Member.child_id == asset.id).order_by(Asset.active.desc(), Asset.id)).first()
    rev = db.get(ClipRevision, asset.revision_id)
    try:
        times = clip_library_media.clock(clip_engine._load_index(media_path(source.work_key)))
        boundaries = [view.start, *(n for n in rev.cuts if view.start < n < view.end), view.end]
        # An adjusted single unit may span two review files, but it has one script interval.
        if asset.first_shot == asset.last_shot:
            boundaries = [view.start, view.end]
        clock = [times[n] for n in boundaries]
    except (OSError, IndexError, KeyError, ValueError, clip_engine.ClipEngineError):
        raise HTTPException(409, "原料帧索引暂不可用") from None
    child_items = []
    for child, src in children:
        if child.end_frame > view.end:
            clipped = next((p for p in candidates.segments(child)
                            if p.start == child.start_frame and p.end == view.end), None)
            if not clipped:
                raise HTTPException(409, "组合动作区间不一致")
            child_items.append(_view_item(clipped, src))
        else:
            child_items.append(_item(child, src))
    owner = _item(asset, source) if view.span else _item(*parent) if parent else None
    parts = [] if view.span else [_view_item(p, source) for p in candidates.segments(asset)]
    actions = list(db.scalars(select(Action.action).where(
        Action.asset_id == asset.id, Action.start_frame < view.end, Action.end_frame > view.start
    ).order_by(Action.position))) if asset.kind == "shot" else []
    return LibraryDetail(item=_view_item(view, source), children=child_items, segments=parts, actions=actions,
                         matched_children=matched, parent=owner, boundaries_ms=clock)


@router.get("/{asset_id}/related")
def related(asset_id: int, user: Reader, db: DB, keep_others: bool = True) -> LibraryRelated:
    asset, source = _one(db, user, asset_id)
    if not asset.family_key:
        raise HTTPException(404, "此素材不属于爆款美好妆造")
    stmt = _scope(db, user, Asset, source.brand_id, source.spu_id).where(
        Asset.active.is_(True), Asset.family_key.is_not(None))
    def unit(a, s):
        return ClipPortraitUnit(
            source_id=s.id, brand_id=s.brand_id, spu_id=s.spu_id, version=s.version,
            name=a.name, subtype=a.subtype, family_key=a.family_key, origin_key=a.origin_key,
            origin_candidates=a.origin_candidates, duration_ms=a.duration_ms,
            first_shot=a.first_shot, last_shot=a.last_shot,
            start_frame=a.start_frame, end_frame=a.end_frame)
    def key(u):
        return u.source_id, u.start_frame, u.end_frame
    target = unit(asset, source)
    rows = db.execute(stmt).all()
    lookup = {key(a): _item(a, s) for a, s in rows}
    used = []
    if keep_others:
        # Retained positions also include edits that have not yet produced clean files.
        revision = db.get(ClipRevision, asset.revision_id)
        try:
            used = [u for u in clip_portraits.portraits(db, source, revision) if key(u) != key(target)]
        except (ValueError, OSError, KeyError, IndexError):
            raise HTTPException(409, "暂时无法核对片内重复") from None
    result = clip_portraits.choices(target, [unit(*r) for r in rows], used=used)
    return LibraryRelated(
        same_origin=[lookup[key(u)] for u in result.same_origin],
        alternatives=[[lookup[key(u)] for u in [o.preferred, *o.other_edits]] for o in result.alternatives],
    )


def _file(db, asset, source, mode, name=None):
    try:
        file = clip_library_media.render(db, asset, source, mode)
    except (OSError, KeyError, ValueError, IndexError, clip_engine.ClipEngineError):
        raise HTTPException(409, "媒体文件缺失或音画校验失败，请核对入库记录") from None
    return FileResponse(file, media_type="image/jpeg" if mode == "cover" else "video/mp4",
                        filename=name, headers=PRIVATE_MEDIA)


@router.get("/{asset_id}/cover")
def cover(asset_id: int, user: Reader, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, _view(asset, segment).media(), source, "cover")


@router.get("/{asset_id}/preview")
def preview(asset_id: int, user: Reader, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, _view(asset, segment).media(), source, "preview")


@router.get("/{asset_id}/playback")
@router.post("/{asset_id}/exports")
def export(asset_id: int, user: Exporter, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    if asset.kind == "fragment":
        raise HTTPException(409, "1～3 帧独立残片仅供核对")
    number = db.get(ClipNameAllocation, (asset.id, asset.name_key))
    if not number:
        raise HTTPException(409, "原料尚未分配编号")
    view = _view(asset, segment)
    suffix = "" if segment is None else f"_片段{segment+1}"
    return _file(db, view.media(), source, "export", f"{number.prefix}_{number.serial:08d}{suffix}.mp4")
