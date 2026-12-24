"""Offline, leave-one-source-out check for developer-confirmed one-take examples.

Run from backend with python -m scripts.clip_one_take_eval. No automatic labels,
media jobs, training files or changes to the original-segment library.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
import sys


@dataclass(frozen=True)
class Shot:
    source: int
    number: int
    seconds: float
    speech: float
    confirmed: bool
    kol: bool = False


def speech_fraction(lines, start, end):
    """Union of actual speech intervals. Ignore songs, screen copy and text edits."""
    if end <= start:
        raise ValueError("镜头时长无效")
    covered = 0
    cursor = start
    for line in sorted(lines, key=lambda x: x["start_ms"]):
        if line["origin"] == "screen":
            continue
        if not isinstance(line.get("is_speech"), bool):
            raise ValueError("口播复核结果缺失")
        if line["is_speech"]:
            stop = min(end, line["end_ms"])
            covered += max(0, stop - max(cursor, line["start_ms"]))
            cursor = max(cursor, stop)
    return covered / (end - start)


def distance(a: Shot, b: Shot):
    # Reference only. A doubling of duration weighs as much as 0% vs 100% speech.
    return math.hypot(math.log2(a.seconds / b.seconds), a.speech - b.speech)


def evaluate(sources: dict[int, list[Shot]], held: int):
    refs = [s for sid, shots in sources.items() if sid != held for s in shots if s.confirmed]
    if len({s.source for s in refs}) < 2:
        raise ValueError("排除待测成片后，至少需要两条其他成片提供已确认样本")

    def nearest(s):
        return min(distance(s, ref) for ref in refs if ref.source != s.source)

    # Illustrate abstention. The radius is fitted only on other sources and
    # has no status as a release threshold or probability.
    radius = max(nearest(ref) for ref in refs)
    shots = sources[held]
    eligible = [s for s in shots if not s.kol]
    ranked = sorted(((nearest(s), s.number) for s in eligible))
    return {
        "source": held, "shots": len(shots), "eligible": len(eligible), "references": len(refs),
        "confirmed": [s.number for s in shots if s.confirmed],
        "longest": max(shots, key=lambda s: s.seconds).number,
        "nearest": ranked[0][1] if ranked else None,
        "radius": round(radius, 4),
        "candidates": [number for score, number in ranked if score <= radius],
    }


def read_sources(db, brand_id, spu_id):
    from sqlalchemy import select

    from app.models import ClipJob, ClipRevision, ClipSource
    from app.services.clip_lab_storage import read_times
    from app.services.clip_originals import ranges

    rows = db.execute(select(ClipSource, ClipRevision).join(ClipRevision, (
        (ClipRevision.source_id == ClipSource.id) & (ClipRevision.version == ClipSource.version)
    )).where(ClipSource.brand_id == brand_id, ClipSource.spu_id == spu_id,
             ClipSource.deleted_at.is_(None), ClipSource.work_key.is_not(None)).order_by(ClipSource.id))
    sources = {}
    for source, revision in rows:
        sid = source.id
        script = db.scalar(select(ClipJob.result).where(
            ClipJob.source_id == sid, ClipJob.kind == "script", ClipJob.status == "ready",
        ).order_by(ClipJob.id.desc()).limit(1))
        try:
            if not script or not isinstance(script.get("lines"), list):
                raise ValueError("文稿未就绪")
            times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
            if len(times) != source.stream_info["frame_count"] + 1:
                raise ValueError("帧索引不完整")
            spans = ranges(db, source, revision)
            known = {g.first_shot for g in spans if g.kind == "one_take"}
            kol = {i for g in spans if g.kind == "kol" for i in range(g.first_shot, g.last_shot + 1)}
            bounds = [0, *revision.cuts, len(times) - 1]
            shots = []
            for n, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
                speech = speech_fraction(script["lines"], times[a], times[b])
                shots.append(Shot(sid, n, (times[b] - times[a]) / 1000, speech, n in known, n in kol))
            sources[sid] = shots
        except (OSError, ValueError, KeyError, IndexError) as exc:
            print(f"跳过成片 {sid}，{exc}", file=sys.stderr)
    return sources


def main():
    parser = argparse.ArgumentParser(description="只读评估一镜到底候选，未标注镜头不作为负例")
    parser.add_argument("--brand-id", required=True, type=int)
    parser.add_argument("--spu-id", required=True, type=int)
    parser.add_argument("--source-id", type=int, help="仅评估指定成片，可用于无标注新片")
    args = parser.parse_args()
    import clip_local
    if not (clip_local.STATE / "app.db").is_file():
        parser.error("本机剪辑工作台数据库不存在")
    clip_local.configure()
    from app.database import SessionLocal
    with SessionLocal() as db:
        sources = read_sources(db, args.brand_id, args.spu_id)
    if args.source_id is None:
        targets = [sid for sid, shots in sources.items() if any(s.confirmed for s in shots)]
    else:
        targets = [args.source_id] if args.source_id in sources else []
    if not targets:
        parser.error("当前商品下没有符合条件的待测成片")
    for sid in targets:
        try:
            result = evaluate(sources, sid)
        except ValueError as exc:
            parser.error(str(exc))
        print("成片 {source}　共 {shots} 镜　推荐段外 {eligible} 镜　其他成片样本 {references} 个　"
              "已确认 {confirmed}　全片最长 {longest}　相似度首位 {nearest}　"
              "实验半径 {radius}　范围内候选 {candidates}".format(**result))


if __name__ == "__main__":
    main()
