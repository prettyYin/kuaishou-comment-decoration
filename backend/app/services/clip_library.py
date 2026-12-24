"""Turn validated local publications into ordered assets without changing the editor's cuts."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models import (
    ClipAsset, ClipAssetAction, ClipAssetGroup, ClipAssetMember, ClipAssetSearchTerm, ClipLibraryMedia,
    ClipNameAllocation, ClipNameCounter, ClipRevision, ClipSource,
)
from app.services import clip_actions as actions
from app.services.clip_action_names import add_library_names
from app.services.clip_catalog import apply_catalog, clean_color_demo
from app.services.clip_engine import RESIDUAL_FRAMES
from app.services.clip_lab_storage import media_path
from app.services.clip_library_media import Piece
from app.services.clip_sections import WHOLE_NAMES

UNKNOWN = "未分类"
KOL = WHOLE_NAMES["kol"]
TAKE = WHOLE_NAMES["one_take"]


def normalized(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def prefix_for(name):
    value = unicodedata.normalize("NFKC", name)
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", value).strip(" ._") or UNKNOWN
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", value):
        value = "_" + value
    # Reserve space for the number, extension and the filesystem's byte limit.
    return value.encode()[:230].decode("utf-8", "ignore").rstrip(" .")


def allocate(db, asset):
    """One atomic increment per new allocation, in the same transaction as the asset."""
    prefix = prefix_for(asset.name)
    key = hashlib.sha256(normalized(prefix).encode()).hexdigest()
    asset.name_key = key
    db.flush()
    previous = db.get(ClipNameAllocation, (asset.id, key))
    if previous:
        return previous
    table = ClipNameCounter
    values = dict(spu_id=asset.spu_id, name_key=key, serial=1)
    if db.get_bind().dialect.name == "sqlite":
        stmt = sqlite_insert(table).values(**values).on_conflict_do_update(
            index_elements=["spu_id", "name_key"], set_={"serial": table.serial + 1})
    else:
        stmt = mysql_insert(table).values(**values).on_duplicate_key_update(serial=table.serial + 1)
    db.execute(stmt)
    number = db.scalar(select(table.serial).where(
        table.spu_id == asset.spu_id, table.name_key == key).with_for_update())
    if number > 99999999:
        raise ValueError("该名称的八位编号已用尽")
    row = ClipNameAllocation(asset_id=asset.id, name_key=key, spu_id=asset.spu_id,
                             prefix=prefix, serial=number)
    db.add(row)
    return row


def _supplement_shots(source, bounds, occupied):
    """Load ungrouped actions and the developer's interval-specific search terms."""
    path = actions.examples_path(source.brand_id, source.spu_id)
    if not path.is_file():
        return {}, {}
    try:
        data = json.loads(path.read_bytes())
        if (data["brand_id"], data["spu_id"]) != (source.brand_id, source.spu_id):
            return {}, {}
        keywords = {}
        for row in data.get("action_keywords", []):
            if row["content_sha256"] == source.content_sha256:
                key = (row["start_frame"], row["end_frame"], row["name"])
                keywords.setdefault(key, []).extend(row["keywords"])
        bank = [(int(e["signature"], 16), actions.Action.model_validate(e)) for e in data["examples"]]
        found = {}
        if bank:
            for n, images in actions.samples(media_path(source.work_key), bounds):
                if n in occupied:
                    continue
                distance, _, match = actions._recognize(int(actions.signature(images), 16), bank)
                if match and distance <= actions.ANCHOR_DISTANCE:
                    unit = dict(category=["使用演示", match.category], name=match.name, children=[])
                    add_library_names(unit)
                    found[n] = unit
        return found, keywords
    except (OSError, KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, actions.cv2.error):
        return {}, {}


@dataclass
class Entry:
    kind: str
    first: int
    last: int
    start: int
    end: int
    data: dict
    original: bool
    slices: list[tuple[Piece, int, int]]
    children: list[Entry] = field(default_factory=list)
    # A clean edition can replace the default file without changing the logical asset's key.
    from_original: bool = False

    def ordered_actions(self):
        if self.children:
            for child in self.children:
                for word, a, b in child.ordered_actions():
                    if a < self.end and b > self.start:
                        yield word, max(a, self.start), min(b, self.end)
        elif spans := self.data.get("profile", {}).get("spans"):
            for part in spans:
                for word in part["name"].split("_"):
                    yield word, part["start"], part["end"]
        elif self.data["name"] not in (UNKNOWN, *WHOLE_NAMES.values()):
            for word in self.data["name"].split("_"):
                yield word, self.start, self.end


def _cover(pieces, start, end):
    """Use the earliest published usable file for each frame; never pad gaps."""
    pos, result = start, []
    while pos < end:
        piece = next((item for item in pieces if item.start <= pos < item.end), None)
        if not piece:
            return []
        stop = min(end, piece.end)
        result.append((piece, pos, stop))
        pos = stop
    return result


def _apply_editions(items, editions):
    """Resolve versions after classification. Never rebuild a protected parent from its children."""
    if not editions:
        return
    speech = [(item.start, item.end) for item in items if item.kind == "shot"
              and (item.data.get("profile") or {}).get("speech")]
    by_start = {p.start: p for p in editions if not any(a < p.end and p.start < b for a, b in speech)}
    for entry in items:
        if (entry.kind not in ("shot", "part", "demo") or entry.data.get("retain_section")
                or (entry.data.get("profile") or {}).get("speech")):
            continue
        wanted = "keep_audio" if entry.data["name"] == UNKNOWN else "silent"
        selected = []
        for _, start, end in entry.slices:
            pos = start
            while pos < end:
                piece = by_start.get(pos) or next((p for p in by_start.values() if p.start < pos < p.end), None)
                if not piece or piece.edition != wanted or piece.end <= pos:
                    break
                stop = min(end, piece.end)
                selected.append((piece, pos, stop))
                pos = stop
            if pos < end:
                break
        else:
            if selected:
                entry.from_original = entry.original
                entry.original = False
                entry.slices = selected


def entries(source, revision, protected, labels, pieces, originals, errors, *, timeline=False, editions=()):
    """The target timeline uses the same units even before their media is published."""
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    barriers = {f for item in protected for f in (item.start_frame, item.end_frame)}
    units = actions.material_units(source, revision, barriers)
    by_shot, groups, covered = {}, [], set()
    for unit in units:
        first, last = unit["first_shot"], unit["last_shot"]
        covered.update(range(first, last + 1))
        if first == last:
            by_shot[first] = unit
        else:
            groups.append(unit)
            for part in unit.get("parts") or [unit]:
                for shot in part["children"]:
                    by_shot[shot["shot"]] = dict(shot, category=part["category"])
    singles, keywords = _supplement_shots(source, bounds, covered)
    by_shot.update(singles)
    spans = {n: item for item in protected for n in range(item.first_shot, item.last_shot + 1)}
    result, shots, folded = [], {}, {}
    for n, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        span = spans.get(n)
        if span and span.kind == "one_take":
            continue
        data = by_shot.get(n, dict(name=UNKNOWN, category=[UNKNOWN]))
        start, end = data.get("start_frame", a), data.get("end_frame", b)
        if not 0 <= start < end <= bounds[-1]:
            raise ValueError("原料索引区间无效")
        if span:
            original = originals.get(span.start_frame)
            slices = _cover([original], start, end) if original else []
        else:
            slices = _cover(pieces, start, end)
        if not slices and not timeline:
            if data.get("review_range") and any(p.start < end and p.end > start for p in pieces):
                errors.append(f"第 {n} 镜原料区间 [{start},{end}) 尚未覆盖完整")
            continue
        kind = "fragment" if end - start <= RESIDUAL_FRAMES else "shot"
        if terms := keywords.get((start, end, data["name"])):
            data = dict(data, search_terms=[*data.get("search_terms", []), *terms])
        if span and span.kind in ("interview", "promo"):
            data = dict(data, retain_section=True)
        item = Entry(kind, n, n, start, end, data, bool(span), slices)
        shots[n] = item
        result.append(item)

    def group(unit, kind):
        first, last = unit["first_shot"], unit["last_shot"]
        children = [shots.get(n) for n in range(first, last + 1)]
        if unit.get("parts"):
            children = [group(part, "part") for part in unit["parts"]]
        if not all(children):
            return None
        if (children[0].start != unit["start_frame"] or children[-1].end != unit["end_frame"]
                or any(l.end != r.start or l.original != r.original for l, r in zip(children, children[1:]))):
            raise ValueError("组合成员区间不连续")
        slices = []
        for child in children:
            if child.kind != "fragment":
                for piece, a, b in child.slices:
                    if slices and slices[-1][0] == piece and slices[-1][2] == a:
                        slices[-1] = (piece, slices[-1][1], b)
                    else:
                        slices.append((piece, a, b))
        if not slices and not timeline:
            return None
        if keywords:
            terms = [t for child in children for t in child.data.get("search_terms", [])]
            unit = dict(unit, search_terms=list(dict.fromkeys([*unit.get("search_terms", []), *terms])))
        if children[0].data.get("retain_section"):
            unit = dict(unit, retain_section=True)
        entry = Entry(kind, first, last, unit["start_frame"], unit["end_frame"],
                      unit, children[0].original, slices, children)
        result.append(entry)
        return entry

    for unit in groups:
        before = len(result)
        outer = group(unit, "demo")
        if outer:
            folded[outer.first] = outer
        else:
            for part in result[before:]:
                folded[part.first] = part
    apply_catalog(source, bounds, barriers, shots, result, folded)
    for item in protected:
        a, b = item.start_frame, item.end_frame
        if a not in originals and not timeline:
            continue
        name = WHOLE_NAMES[item.kind]
        children = []
        if item.kind != "one_take":
            n = item.first_shot
            while n <= item.last_shot:
                child = folded.get(n) or shots[n]
                children.append(child)
                n = child.last + 1
        data = dict(name=name, category=[name], person=labels.get((a, b)))
        result.append(Entry(item.kind, item.first_shot, item.last_shot, a, b, data, True,
                            [] if timeline else [(originals[a], a, b)], children))
    _apply_editions(result, editions)
    if editions:
        clean_color_demo(result)
    return result


def _identity(source, revision, item):
    # Whole originals survive re-numbering. Only their membership depends on the editor revision.
    scope = "whole" if item.kind in WHOLE_NAMES else revision.id
    if source.destination == "material":
        # Preserve usage counts, removals and filenames on unchanged intervals after proofreading.
        scope = "material"
    original = item.original or item.from_original
    return f"{source.spu_id}/{source.id}/{scope}/{item.kind}/{int(original)}/{item.start}/{item.end}"


def _publish_one(db, source, revision, times, item, asset, media, children):
    data = item.data
    slices = [[media[p.key].id, a, b] for p, a, b in item.slices]
    if not asset:
        asset = ClipAsset(source_key=_identity(source, revision, item), spu_id=source.spu_id,
                          source_id=source.id, created_by=revision.created_by, kind=item.kind,
                          start_frame=item.start, end_frame=item.end, original=item.original,
                          slices=slices, name_key="", name=data["name"])
        db.add(asset)
    elif asset.deleted_at:
        return None
    if asset.name == UNKNOWN:
        asset.name = data["name"]
    # A second publication may repair a missing file, but cannot silently replace a valid edit.
    if asset.original != item.original or any(p.edition for p, _, _ in item.slices):
        asset.original = item.original
        asset.slices = slices
    elif asset.slices != slices and not {mid for mid, _, _ in asset.slices}.issubset(m.id for m in media.values()):
        asset.slices = slices
    asset.active = True
    asset.revision_id = revision.id
    asset.first_shot, asset.last_shot = item.first, item.last
    asset.duration_ms = max(1, round(sum(times[b] - times[a] for _, a, b in item.slices)))
    keep_name = asset.name != data["name"]
    if not keep_name:
        asset.display_name = data.get("display_name", asset.name)
        asset.category = data["category"][0]
        asset.subtype = data["category"][1] if len(data["category"]) > 1 else None
    asset.review_range = data.get("review_range")
    asset.person = data.get("person")
    asset.family_key = data.get("family_key")
    asset.origin_key = data.get("origin_key")
    asset.origin_candidates = data.get("origin_candidates", [])
    db.flush()
    if item.kind != "fragment":
        allocate(db, asset)
    db.execute(delete(ClipAssetMember).where(ClipAssetMember.parent_id == asset.id))
    for i, child in enumerate(children):
        if child:
            db.add(ClipAssetMember(parent_id=asset.id, position=i, child_id=child.id))
    if not keep_name:
        for model in (ClipAssetAction, ClipAssetSearchTerm, ClipAssetGroup):
            db.execute(delete(model).where(model.asset_id == asset.id))
        asset.profile = data.get("profile")
        if asset.profile and asset.profile["spans"]:
            asset.profile = dict(asset.profile, spans=[
                dict(p, duration_ms=max(1, round(times[p["end"]] - times[p["start"]])))
                for p in asset.profile["spans"]])
        for group in sorted({asset.category, *(asset.profile or {}).get("groups", [])}):
            db.add(ClipAssetGroup(asset_id=asset.id, group_name=group))
        for i, (word, a, b) in enumerate(item.ordered_actions()):
            db.add(ClipAssetAction(asset_id=asset.id, position=i, action=word, start_frame=a, end_frame=b))
        terms = [asset.category, asset.name, asset.display_name, *data.get("search_terms", [])]
        if asset.person:
            terms.append(asset.person)
        for word in sorted({normalized(t) for t in terms if t and len(t) <= 160}):
            db.add(ClipAssetSearchTerm(asset_id=asset.id, term=word))
    return asset


def publish(db, source, revision, times, items):
    """Caller fences the lease and takes a write lock before loading previous publications."""
    db.execute(update(ClipSource).where(ClipSource.id == source.id)
               .values(updated_at=ClipSource.updated_at))
    existing = {a.source_key: a for a in db.scalars(select(ClipAsset).where(
        ClipAsset.source_id == source.id).execution_options(include_deleted=True).with_for_update())}
    files = {m.storage_key: m for m in db.scalars(select(ClipLibraryMedia).where(
        ClipLibraryMedia.source_id == source.id).with_for_update())}
    media = {}
    for item in items:
        for p, _, _ in item.slices:
            if p.key in media:
                continue
            row = files.get(p.key)
            if not row:
                row = ClipLibraryMedia(source_id=source.id, storage_key=p.key, job_id=p.job_id,
                                       start_frame=p.start, end_frame=p.end)
                db.add(row)
            if (row.start_frame, row.end_frame) != (p.start, p.end):
                raise ValueError("媒体文件与历史区间冲突")
            row.stamp = p.stamp
            media[p.key] = row
    db.flush()
    saved = {}
    for entry in items:
        saved[id(entry)] = _publish_one(db, source, revision, times, entry,
            existing.get(_identity(source, revision, entry)), media, [saved[id(c)] for c in entry.children])
    live = {a.id for a in saved.values() if a}
    for asset in existing.values():
        if (source.destination == "material" or asset.revision_id == revision.id) and asset.id not in live:
            asset.active = False
        elif (revision.version == source.version and asset.original and asset.id not in live
              and asset.kind in WHOLE_NAMES):
            asset.active = False
    db.flush()
    # Compare complete intervals, never the relative publication order of two workers.
    versions = dict(db.execute(select(ClipRevision.id, ClipRevision.version)
                               .where(ClipRevision.source_id == source.id)).all())
    assets = list(db.scalars(select(ClipAsset).where(ClipAsset.source_id == source.id,
                                                     ClipAsset.active.is_(True))))
    coverage = {}
    for version in sorted(versions.values(), reverse=True):
        current = [a for a in assets if versions[a.revision_id] == version]
        for asset in current:
            pos = asset.start_frame
            for a, b in sorted(coverage.items()):
                if a > pos:
                    break
                pos = max(pos, b)
            if pos >= asset.end_frame or (asset.original and version != source.version):
                asset.active = False
        for asset in current:
            if asset.active and asset.kind in ("shot", *WHOLE_NAMES):
                coverage[asset.start_frame] = max(asset.end_frame, coverage.get(asset.start_frame, 0))
    return len(live)
