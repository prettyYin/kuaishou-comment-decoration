"""Build a local action vocabulary from explicit developer examples only."""
from __future__ import annotations

import argparse
from pathlib import Path

from pydantic import BaseModel, Field


def build(path: Path, db) -> Path:
    from sqlalchemy import select

    from app.models import ClipRevision, ClipSource
    from app.services.clip_actions import Action, Example, examples_path, publish, samples, signature
    from app.services.clip_lab_storage import media_path

    class Label(Action):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        shot: int = Field(gt=0)

    class DisplayRun(BaseModel):
        source_id: int = Field(gt=0)
        version: int = Field(gt=0)
        category: str = Field(min_length=1, max_length=40)
        first_shot: int = Field(gt=0)
        last_shot: int = Field(gt=0)

    class Training(BaseModel):
        brand_id: int = Field(gt=0)
        spu_id: int = Field(gt=0)
        examples: list[Label] = Field(default_factory=list)
        display_runs: list[DisplayRun] = Field(default_factory=list)

    training = Training.model_validate_json(path.read_bytes())
    if not training.examples and not training.display_runs:
        raise ValueError("样本表为空，未替换本机动作词库")
    examples, memberships = {}, {}
    for sid, version in sorted({(x.source_id, x.version) for x in [*training.examples, *training.display_runs]}):
        source, revision = db.execute(select(ClipSource, ClipRevision).join(
            ClipRevision, ClipRevision.source_id == ClipSource.id
        ).where(ClipSource.id == sid, ClipSource.deleted_at.is_(None), ClipRevision.version == version,
                ClipSource.brand_id == training.brand_id, ClipSource.spu_id == training.spu_id)).one()
        bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
        frames = dict(samples(media_path(source.work_key), bounds))
        def record(item):
            if item.shot not in frames:
                raise ValueError(f"成片 {sid} 版本 {version} 第 {item.shot} 镜没有可用的缩略图")
            key = signature(frames[item.shot])
            example = Example(signature=key, **item.model_dump()).model_dump()
            if examples.setdefault(key, example) != example:
                raise ValueError("同一画面存在冲突的动作标注")
            return key

        for item in training.examples:
            if (item.source_id, item.version) == (sid, version):
                record(item)
        for index, run in enumerate(training.display_runs):
            if (run.source_id, run.version) != (sid, version):
                continue
            if not run.first_shot < run.last_shot < len(bounds):
                raise ValueError("连续展示须覆盖同一版本至少两个有效镜头")
            for shot in range(run.first_shot, run.last_shot + 1):
                key = record(Label(source_id=sid, version=version, shot=shot,
                                   category=run.category, stage=3, name="展示美好"))
                memberships.setdefault(key, set()).add(index)
    for key, indices in memberships.items():
        examples[key]["display_sets"] = sorted(indices)
    dest = examples_path(training.brand_id, training.spu_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    publish(dest, dict(brand_id=training.brand_id, spu_id=training.spu_id, examples=list(examples.values())))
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
