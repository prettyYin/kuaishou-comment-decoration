"""Offline developer audit for published library positions. No writes or media processing."""
from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy import select


def report(db, brand_id: int, spu_id: int) -> str:
    from app.models import ClipAsset, ClipAssetMember, ClipSource
    from app.services.clip_candidates import Pool, View, plan

    rows = db.execute(select(ClipAsset, ClipSource).join(ClipSource, ClipAsset.source_id == ClipSource.id)
                      .where(ClipSource.brand_id == brand_id, ClipSource.spu_id == spu_id,
                             ClipSource.deleted_at.is_(None), ClipAsset.deleted_at.is_(None),
                             ClipAsset.spu_id == spu_id, ClipAsset.active.is_(True))
                      .order_by(ClipAsset.source_id, ClipAsset.start_frame, ClipAsset.end_frame.desc())).all()
    sources = {s.id: s.original_name for _, s in rows}
    assets = [a for a, _ in rows]
    parents = {a.id for a in assets if a.kind in ("demo", "part")}
    embedded = set(db.scalars(select(ClipAssetMember.child_id).where(ClipAssetMember.parent_id.in_(parents))))
    retained = set(db.scalars(select(ClipAssetMember.child_id).where(
        ClipAssetMember.parent_id.in_([a.id for a in assets if a.kind == "kol"]))))
    pool = Pool(assets)

    def title(view):
        a = view.asset
        shots = str(a.first_shot) + (f"～{a.last_shot}" if a.last_shot > a.first_shot else "")
        name = view.span["name"] if view.span else a.display_name
        return f"{shots} · {name}".replace("|", "／").replace("\n", " ")

    def link(view):
        return f"[{title(view)}](http://127.0.0.1:15173/clip-lab/review/{view.asset.source_id}?frame={view.start})"

    summary = ["# 原料库替换候选核对", "",
               "范围为当前可用的普通原料。爆款美好妆造、整段推荐、一镜到底和残片另行处理。"
               "推荐段按直接成员展开，其他位置优先采用完整组合。"
               "多个位置同时试配时先分配候选较少的位置，保留无匹配位置。数值只表示预检，未生成成片。", "",
               "| 成片 | 普通条目 | 待补标 | 不重叠位置 | 有候选 | 同时试配 | 保留 |",
               "|---|---:|---:|---:|---:|---:|---:|"]
    details = []
    for sid, name in sources.items():
        name = name.replace("|", "／").replace("\n", " ")
        ordinary = [a for a in assets if a.source_id == sid and not a.family_key
                    and a.kind in ("shot", "demo", "part")]
        pending = [a for a in ordinary if not a.profile]
        positions = []
        for a in ordinary:
            if ((a.original and a.id not in retained) or (not a.original and a.id in embedded)
                    or (positions and a.start_frame < positions[-1].end)):
                continue
            positions.append(View(a))
        decisions = plan(pool, positions)
        available = replaced = 0
        details.extend(["", f"## {name}", "", "| 镜头与用途 | 时长 | 候选数 | 试配结果或保留原因 |",
                        "|---|---:|---:|---|"])
        for v, (selected, reason) in zip(positions, decisions):
            count = len(pool.find(v, local=bool(v.profile.get("scene"))).choices)
            available += int(count > 0)
            replaced += int(selected is not None)
            result = f"{sources[selected.asset.source_id]} · {link(selected)}" if selected else reason
            details.append(f"| {link(v)} | {v.duration/1000:.2f} 秒 | {count} | {result} |")
        summary.append(f"| {name} | {len(ordinary)} | {len(pending)} | {len(positions)} | "
                       f"{available} | {replaced} | {len(positions)-replaced} |")
        if pending:
            details.extend(["", "### 待开发者确认", "", *(f"- {link(View(a))}" for a in pending)])
        other = [View(a) for a in ordinary if all(v.asset.id != a.id for v in positions)]
        if other:
            details.extend(["", "### 子镜、子组与交叠方案", "",
                            "独立使用时的候选数量另列。连续动作内局部替换还须通过相邻画面核对。", "",
                            "| 镜头 | 独立使用 | 组内局部 | 无独立候选的原因 |", "|---|---:|---:|---|"])
            for v in other:
                independent = pool.find(v)
                local = str(len(pool.find(v, local=True).choices)) if v.profile.get("scene") else "—"
                details.append(f"| {link(v)} | {len(independent.choices)} | {local} | "
                               f"{independent.reason or '—'} |")
    return "\n".join(summary + details) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按商品生成本地原料库候选核对报告")
    parser.add_argument("brand_id", type=int)
    parser.add_argument("spu_id", type=int)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    import clip_local
    clip_local.configure()
    from app.database import SessionLocal

    with SessionLocal() as session:
        args.output.write_text(report(session, args.brand_id, args.spu_id), encoding="utf-8")
