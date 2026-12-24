"""Build a local action vocabulary from explicit developer examples only."""
from __future__ import annotations

import argparse
from pathlib import Path

from pydantic import BaseModel, Field


def _interval_signature(work: Path, start: int, end: int) -> str:
    """Developer-only sample for an interval whose midpoint isn't on the review sheet."""
    import cv2

    from app.services.clip_actions import action_crop, signature

    cap = cv2.VideoCapture(str(work / "preview.mp4"))
    try:
        pair = []
        for pos in (start, (start + end - 1) // 2):
            cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
            ok, image = cap.read()
            if not ok or round(cap.get(cv2.CAP_PROP_POS_FRAMES)) != pos + 1:
                raise ValueError(f"无法提取原料区间第 {pos} 帧")
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            scale = 256 / max(gray.shape)
            pair.append(action_crop(cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)))
        return signature(pair)
    finally:
        cap.release()


def build(path: Path, db) -> Path:
    from sqlalchemy import select

    from app.models import ClipRevision, ClipSource
    from app.services.clip_actions import (
        Action, DemoPart, DemoSequence, Example, Portrait, PortraitCut, PortraitExample, PortraitOrigin,
        PORTRAIT_CATEGORY, Word, examples_path, publish, samples, signature,
    )
    from app.services.clip_engine import RESIDUAL_FRAMES
    from app.services.clip_catalog import CatalogLabel
    from app.services.clip_sections import Section
    from app.services.clip_lab_storage import media_path

    class Label(Action):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        shot: int = Field(gt=0)
        keywords: list[Word] = Field(default_factory=list)

    class DisplayRun(BaseModel):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        category: str = Field(min_length=1, max_length=40)
        first_shot: int = Field(gt=0)
        last_shot: int = Field(gt=0)

    class Part(BaseModel):
        first_shot: int = Field(gt=0)
        last_shot: int = Field(gt=0)
        selling_point: str = Field(min_length=1, max_length=40)

    class SequenceLabel(BaseModel):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        parts: list[Part] = Field(min_length=2)

    class Reference(BaseModel):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        first_shot: int = Field(gt=0)

    class Boundary(Reference):
        boundary: int = Field(gt=0)

    class PortraitReference(Reference):
        origin_key: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"^\S+$")

    class PortraitLabel(Portrait):
        references: list[PortraitReference] = Field(min_length=1)

    class Training(BaseModel):
        brand_id: int = Field(gt=0)
        spu_id: int = Field(gt=0)
        examples: list[Label] = Field(default_factory=list)
        display_runs: list[DisplayRun] = Field(default_factory=list)
        sequences: list[SequenceLabel] = Field(default_factory=list)
        portraits: list[PortraitLabel] = Field(default_factory=list)
        portrait_cuts: list[Boundary] = Field(default_factory=list)
        sections: list[Section] = Field(default_factory=list)
        catalog: list[CatalogLabel] = Field(default_factory=list)

    training = Training.model_validate_json(path.read_bytes())
    if not training.examples and not training.display_runs and not training.portraits and not training.catalog and not training.sections:
        raise ValueError("样本表为空，未替换本机动作词库")
    examples, memberships, sequences = {}, {}, []
    action_keywords = []
    catalog = {}
    sections = []
    variants = {p.family_key: [] for p in training.portraits}
    if len(variants) != len(training.portraits):
        raise ValueError(f"同一画面的不同剪法请放在同一条{PORTRAIT_CATEGORY}标注下")
    origins = {p.family_key: [] for p in training.portraits}
    confirmed = {}
    owners, corrections = {}, []
    annotations = [*training.examples, *training.display_runs, *training.sequences, *training.portrait_cuts,
                   *training.catalog, *training.sections, *(r for p in training.portraits for r in p.references)]
    for sid, version in sorted({(x.source_id, x.version) for x in annotations}):
        source, revision = db.execute(select(ClipSource, ClipRevision).join(
            ClipRevision, ClipRevision.source_id == ClipSource.id
        ).where(ClipSource.id == sid, ClipSource.deleted_at.is_(None), ClipRevision.version == version,
                ClipSource.brand_id == training.brand_id, ClipSource.spu_id == training.spu_id)).one()
        bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
        work = media_path(source.work_key)
        frames = dict(samples(work, bounds))

        def fingerprint(shot):
            if shot not in frames:
                raise ValueError(f"成片 {sid} 版本 {version} 第 {shot} 镜没有可用的缩略图")
            return signature(frames[shot])

        def record(item):
            key = fingerprint(item.shot)
            example = Example(signature=key, **item.model_dump()).model_dump()
            if examples.setdefault(key, example) != example:
                raise ValueError("同一画面存在冲突的动作标注")
            return key

        for item in training.sections:
            if (item.source_id, item.version) == (sid, version):
                row = item.compile(source.content_sha256, bounds, fingerprint)
                for other in sections:
                    if (other["digest"] == row["digest"] and (row["kind"] == "action") == (other["kind"] == "action")
                            and other["bounds"][0] < row["bounds"][-1] and row["bounds"][0] < other["bounds"][-1]):
                        raise ValueError("同一层级的段落标注有重叠")
                sections.append(row)
        for item in training.catalog:
            if (item.source_id, item.version) == (sid, version):
                row = item.compile(source.content_sha256, bounds, fingerprint)
                key = (source.content_sha256, item.kind, tuple(row["bounds"]), row["end"])
                if catalog.setdefault(key, row) != row:
                    raise ValueError("同一素材区间存在冲突的分类标注")
        labels = {}
        for item in training.examples:
            if (item.source_id, item.version) == (sid, version):
                record(item)
                labels[item.shot] = item
                if item.keywords:
                    # A reused visual may carry a different narration in another cut.
                    action_keywords.append(dict(content_sha256=source.content_sha256,
                                                start_frame=bounds[item.shot - 1], end_frame=bounds[item.shot],
                                                name=item.name, keywords=item.keywords))
        for index, run in enumerate(training.display_runs):
            if (run.source_id, run.version) != (sid, version):
                continue
            if not run.first_shot < run.last_shot < len(bounds):
                raise ValueError("连续展示须覆盖同一版本至少两个有效镜头")
            for shot in range(run.first_shot, run.last_shot + 1):
                # The opening shot may show blending before the finished look.
                start = labels.get(shot)
                if (shot == run.first_shot and start and start.category == run.category
                        and start.stage == 2 and start.name.endswith("_展示美好")):
                    key = record(start)
                else:
                    key = record(Label(source_id=sid, version=version, shot=shot,
                                       category=run.category, stage=3, name="展示美好"))
                memberships.setdefault(key, set()).add(index)
        for sequence in training.sequences:
            if (sequence.source_id, sequence.version) != (sid, version):
                continue
            parts = []
            after = sequence.parts[0].first_shot
            for part in sequence.parts:
                if not after == part.first_shot < part.last_shot < len(bounds):
                    raise ValueError("连续演示的各段应首尾相接、互不重叠且各含至少两镜")
                after = part.last_shot + 1
                parts.append(DemoPart(selling_point=part.selling_point,
                                      signatures=[fingerprint(n) for n in range(part.first_shot, after)]))
            sequences.append(DemoSequence(parts=parts))
        adjusted = {}
        effective = bounds.copy()
        for cut in training.portrait_cuts:
            if (cut.source_id, cut.version) != (sid, version):
                continue
            i = cut.first_shot
            if i not in frames or i + 1 not in frames or i in adjusted or i + 1 in adjusted:
                raise ValueError("原料边界必须对应两个可用且未调整的相邻镜头")
            left, old, right = bounds[i - 1:i + 2]
            if min(cut.boundary - left, right - cut.boundary) <= RESIDUAL_FRAMES:
                raise ValueError("原料边界超过区间或会生成过短镜头")
            sigs = (_interval_signature(work, left, cut.boundary), _interval_signature(work, cut.boundary, right))
            corrections.append(PortraitCut(content_sha256=source.content_sha256, original=(left, old, right),
                                           boundary=cut.boundary, signatures=sigs))
            adjusted.update(enumerate(sigs, i))
            effective[i] = cut.boundary
        singles = set()
        for p in training.portraits:
            for ref in p.references:
                if (ref.source_id, ref.version) != (sid, version):
                    continue
                if len(p.actions) == 1:
                    singles.add(ref.first_shot)
                row = []
                for step in range(len(p.actions)):
                    shot = ref.first_shot + step
                    key = adjusted.get(shot) or fingerprint(shot)
                    owner = (p.family_key, step)
                    if owners.setdefault(key, owner) != owner:
                        raise ValueError(f"同一画面存在冲突的{PORTRAIT_CATEGORY}标注")
                    row.append(key)
                if row not in variants[p.family_key]:
                    variants[p.family_key].append(row)
                if ref.origin_key is not None:
                    start = effective[ref.first_shot - 1]
                    end = effective[ref.first_shot - 1 + len(row)]
                    span = (source.content_sha256, start, end)
                    if span in confirmed:
                        if confirmed[span] != ref.origin_key:
                            raise ValueError("同一成片区间不能同时确认来自两条创作者原片")
                        continue
                    confirmed[span] = ref.origin_key
                    origins[p.family_key].append(PortraitOrigin(
                        origin_key=ref.origin_key, content_sha256=source.content_sha256,
                        start_frame=start, end_frame=end,
                    ))
        if not adjusted.keys() <= singles:
            raise ValueError("原料边界两侧均须独立标注为单镜")
    if owners.keys() & examples.keys():
        raise ValueError(f"同一画面不能同时标为使用演示和{PORTRAIT_CATEGORY}")
    portraits = [PortraitExample(**p.model_dump(exclude={"references"}), variants=variants[p.family_key],
                                 origins=origins[p.family_key])
                 for p in training.portraits]
    for seq in sequences:
        if any(key not in examples for part in seq.parts for key in part.signatures):
            raise ValueError("连续演示含未标注的动作，未替换本机动作词库")
    for key, indices in memberships.items():
        examples[key]["display_sets"] = sorted(indices)
    dest = examples_path(training.brand_id, training.spu_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    publish(dest, dict(brand_id=training.brand_id, spu_id=training.spu_id, examples=list(examples.values()),
                       action_keywords=action_keywords, catalog=list(catalog.values()), sections=sections,
                       sequences=[s.model_dump() for s in sequences],
                       portraits=[p.model_dump() for p in portraits],
                       portrait_cuts=[c.model_dump() for c in corrections]))
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从完整的开发者样本表重建本地商品动作词库")
    parser.add_argument("labels", type=Path)
    args = parser.parse_args()
    import clip_local
    clip_local.configure()
    from app.database import SessionLocal

    with SessionLocal() as session:
        print(build(args.labels, session))
