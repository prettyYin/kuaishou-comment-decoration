"""Recheck local script jobs without regenerating their lines, edits or audio files."""
from __future__ import annotations

import argparse


def recheck(source_id: int) -> tuple[int, int]:
    from sqlalchemy import select, update

    from app.database import SessionLocal
    from app.models import ClipJob, ClipSource
    from app.services import clip_script, clip_speech
    from app.services.clip_lab_storage import media_path

    with SessionLocal() as db:
        row = db.execute(select(ClipJob.id, ClipJob.result, ClipSource.work_key)
                         .join(ClipSource, ClipJob.source_id == ClipSource.id)
                         .where(ClipJob.source_id == source_id, ClipJob.kind == "script",
                                ClipJob.status == "ready", ClipSource.deleted_at.is_(None))
                         .order_by(ClipJob.id.desc()).limit(1)).first()
    if not row:
        raise ValueError(f"成片 {source_id} 没有可复核的文稿")
    job_id, before, key = row
    work = media_path(key)
    after = clip_speech.review(work, work / clip_script.ENGINE, before)
    if before != after:
        after["revision"] = before["revision"] + 1
        with SessionLocal.begin() as db:
            updated = db.execute(update(ClipJob).where(
                ClipJob.id == job_id, ClipJob.status == "ready",
                ClipJob.result["revision"].as_integer() == before["revision"],
            ).values(result=after).execution_options(synchronize_session=False))
            if updated.rowcount != 1:
                raise RuntimeError("文稿已更新，本次结果未写入，请重试")
    return sum(line["is_speech"] for line in after["lines"]), after["revision"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按成片 ID 在本地复核背景歌声")
    parser.add_argument("source_ids", type=int, nargs="+")
    args = parser.parse_args()
    import clip_local

    clip_local.configure()
    for sid in args.source_ids:
        count, revision = recheck(sid)
        print(f"成片 {sid} · 口播 {count} 句 · 文稿版本 {revision}")
