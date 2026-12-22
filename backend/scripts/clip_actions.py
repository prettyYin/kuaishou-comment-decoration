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

    class Training(BaseModel):
        brand_id: int = Field(gt=0)
        spu_id: int = Field(gt=0)
        examples: list[Label] = Field(min_length=1)

    training = Training.model_validate_json(path.read_bytes())
    examples = {}
    for sid, version in sorted({(x.source_id, x.version) for x in training.examples}):
        source, revision = db.execute(select(ClipSource, ClipRevision).join(
            ClipRevision, ClipRevision.source_id == ClipSource.id
        ).where(ClipSource.id == sid, ClipSource.deleted_at.is_(None), ClipRevision.version == version,
                ClipSource.brand_id == training.brand_id, ClipSource.spu_id == training.spu_id)).one()
        bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
        frames = dict(samples(media_path(source.work_key), bounds))
        for item in training.examples:
            if (item.source_id, item.version) != (sid, version):
                continue
            if item.shot not in frames:
                raise ValueError(f"成片 {sid} 版本 {version} 第 {item.shot} 镜没有可用的缩略图")
            key = signature(frames[item.shot])
            example = Example(signature=key, **item.model_dump()).model_dump()
            if examples.setdefault(key, example) != example:
                raise ValueError("同一画面存在冲突的动作标注")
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
