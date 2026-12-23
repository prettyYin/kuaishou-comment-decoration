"""The public library projects only finished, authorised assets. No matching evidence or paths."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import aliased

from app.api.deps import DEMO_BRAND_CODE, apply_brand_scope, assert_not_pure_viewer
from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Importer, Reader
from app.models import (
    Brand, BrandSpu, ClipAsset as Asset, ClipAssetMember as Member,
    ClipAssetSearchTerm as Term, ClipLibraryImport as Import,
    ClipNameAllocation, ClipRevision, ClipSource,
)
from app.schemas.clip_lab import ClipPortraitUnit
from app.schemas.clip_library import (
    LibraryDetail, LibraryImportItem, LibraryItem, LibraryPage, LibraryRelated, LibraryRetry,
)
from app.services import clip_engine, clip_library, clip_library_media, clip_portraits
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
        id=asset.id, source_id=source.id, original_name=source.original_name,
        original=asset.original, kind=asset.kind, display_name=asset.display_name,
        category=asset.category, subtype=asset.subtype, person=asset.person,
        duration_ms=asset.duration_ms, first_shot=asset.first_shot, last_shot=asset.last_shot,
        start_frame=asset.start_frame, end_frame=asset.end_frame,
        has_children=asset.kind in ("demo", "part", "kol"), portrait=bool(asset.family_key),
    )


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
        stmt = stmt.where(Asset.category == category)
    if subtype:
        stmt = stmt.where(Asset.subtype == subtype)
    parent = aliased(Asset)
    # A search lifts an embedded demonstration out of a recommendation. Its own members
    # remain reachable through the result instead of multiplying rows or page counts.
    hidden = select(Member.child_id).join(parent, Member.parent_id == parent.id).where(
        parent.active.is_(True), parent.deleted_at.is_(None), Member.child_id == Asset.id)
    if words or category or subtype:
        hidden = hidden.where(parent.kind != "kol")
        if category:
            hidden = hidden.where(parent.category == category)
        if subtype:
            hidden = hidden.where(parent.subtype == subtype)
        if words:
            hidden = hidden.where(_matches(parent, words))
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
            page: int = Query(1, ge=1)) -> list[LibraryImportItem]:
    stmt = _scope(db, user, Import, brand_id, spu_id).order_by(
        (Import.status == "ready"), Import.updated_at.desc(), Import.id.desc())
    return [LibraryImportItem(id=r.id, status=r.status, count=r.count, errors=r.errors,
                              progress=r.progress, original_name=s.original_name)
            for r, s in db.execute(stmt.offset((page-1)*50).limit(50))]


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


@router.get("/{asset_id}")
def detail(asset_id: int, user: Reader, db: DB, search: str = Query("", max_length=160)) -> LibraryDetail:
    asset, source = _one(db, user, asset_id)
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
        boundaries = [asset.start_frame, *(n for n in rev.cuts if asset.start_frame < n < asset.end_frame),
                      asset.end_frame]
        # An adjusted single unit may span two review files, but it has one script interval.
        if asset.first_shot == asset.last_shot:
            boundaries = [asset.start_frame, asset.end_frame]
        clock = [times[n] for n in boundaries]
    except (OSError, IndexError, KeyError, ValueError, clip_engine.ClipEngineError):
        raise HTTPException(409, "原料帧索引暂不可用") from None
    return LibraryDetail(item=_item(asset, source), children=[_item(*row) for row in children],
                         matched_children=matched, parent=_item(*parent) if parent else None, boundaries_ms=clock)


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
def cover(asset_id: int, user: Reader, db: DB) -> FileResponse:
    return _file(db, *_one(db, user, asset_id), "cover")


@router.get("/{asset_id}/preview")
def preview(asset_id: int, user: Reader, db: DB) -> FileResponse:
    return _file(db, *_one(db, user, asset_id), "preview")


@router.post("/{asset_id}/exports")
def export(asset_id: int, user: Exporter, db: DB) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    if asset.kind == "fragment":
        raise HTTPException(409, "1～3 帧独立残片仅供核对")
    number = db.get(ClipNameAllocation, (asset.id, asset.name_key))
    if not number:
        raise HTTPException(409, "原料尚未分配编号")
    return _file(db, asset, source, "export", f"{number.prefix}_{number.serial:08d}.mp4")
