"""Publication and accounting share the worker's lease-fenced transaction."""
import shutil
from collections import defaultdict
from datetime import timedelta, timezone
from bisect import bisect_left

from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.config import settings
from app.models import ClipAsset, ClipAssetMember, ClipJob
from app.models.clip_studio import ClipOutput, ClipOutputSerial, ClipPlacement
from app.services import clip_library, clip_remix
from app.services.clip_combinations import picture
from app.schemas.clip_remix import output_duration

BEIJING = timezone(timedelta(hours=8))


def estimate(source, plan=None):
    ms = source.stream_info["duration_ms"]
    factor = max(1., plan.duration_ms / ms) if plan and ms else 1.
    return int(max(source.size_bytes*3, ms*1800, 8*1024**2) * factor)


def available(db):
    queued = db.scalar(select(func.sum(ClipOutput.estimate)).join(ClipJob, ClipJob.id == ClipOutput.job_id)
                       .where(ClipJob.status.in_(("queued", "processing")))) or 0
    return max(0, shutil.disk_usage(settings.CLIP_MEDIA_ROOT).free-queued)


def reserve(user, source, pictures):
    return clip_remix.digest([user, source, pictures])


def add(db, user, studio, picks, batch, parent, submitted, brand, product):
    source = studio.main.source
    plan, frozen = studio.plan(picks)
    job = ClipJob(source_id=source.id, revision_id=studio.main.revision.id, kind="remix", created_by=user.id,
                  result=dict(plan=plan.model_dump(), inputs=frozen, studio=True))
    db.add(job)
    db.flush()
    photos = picture(picks)
    details = dict(brand=brand, product=product, author=user.display_name or user.username,
                   name=source.original_name, pictures=photos, repeat=sum(p.repeat for p in picks),
                   total=studio.total, scale=studio.scale, replaced=plan.replaced, seconds=plan.duration_ms/1000,
                   fixed=[p.row.start_frame for p in picks if p.pinned])
    db.add(ClipOutput(job_id=job.id, source_id=source.id, user_id=user.id, trial=studio.trial,
                      parent_id=parent, batch=batch, submitted=submitted, estimate=estimate(source, plan),
                      reservation=reserve(user.id, source.id, photos), details=details))
    return job.id


def allocate_name(db, out):
    d = out.details
    name = clip_library.prefix_for(d["author"] + d["product"]).encode()[:205].decode("utf8", "ignore")
    prefix = f"{out.submitted.month}.{out.submitted.day}-{name}(红脉工坊)"
    table = ClipOutputSerial
    fields = dict(prefix=prefix, serial=1)
    if db.get_bind().dialect.name == "sqlite":
        db.execute(sqlite_insert(table).values(**fields).on_conflict_do_update(
            index_elements=[table.prefix], set_=dict(serial=table.serial+1)))
    else:
        db.execute(mysql_insert(table).values(**fields).on_duplicate_key_update(serial=table.serial+1))
    serial = db.scalar(select(table.serial).filter_by(prefix=prefix).with_for_update())
    return f"{prefix}-{serial}.mp4"


def publish(db, job):
    out = db.get(ClipOutput, job.id)
    if not out or not out.reservation:
        raise ValueError("生成名额已释放")
    inputs, plan = clip_remix.validate(db, job)
    out.filename = allocate_name(db, out)
    members = defaultdict(list)
    assets = {a.id: a for a in db.scalars(select(ClipAsset).where(
        ClipAsset.revision_id.in_([m.revision.id for m in inputs.movies.values()]),
        ClipAsset.active.is_(True)))}
    for parent, child in db.execute(select(ClipAssetMember.parent_id, ClipAssetMember.child_id)
                                    .where(ClipAssetMember.parent_id.in_(assets))):
        if child in assets:
            members[parent].append(child)

    def credit(a, at, x, y, start_ms, factor, parent=None):
        movie = inputs.movies[a.source_id]
        duration = (movie.times[y]-movie.times[x])*factor
        db.add(ClipPlacement(output_id=job.id, start_frame=at, asset_id=a.id,
                             details=dict(source=a.source_id, revision=a.revision_id, parent=parent,
                                          kind=a.kind, origin=a.origin_key, family=a.family_key,
                                          copies=(a.profile or {}).get("copies", []), frames=[x, y],
                                          start_ms=start_ms, duration_ms=duration, speed=1/factor)))
        for child_id in members[a.id]:
            child = assets[child_id]
            first, last = max(x, child.start_frame), min(y, child.end_frame)
            if first < last:
                credit(child, at, first, last, start_ms+(movie.times[first]-movie.times[x])*factor,
                       factor, a.id)

    kept, shifts, cursor = [], {}, 0.
    for row in plan.positions:
        start_ms = cursor
        cursor += output_duration(row)
        v = row.replacement
        if v and v.edits:
            from app.services.clip_subshots import intervals
            donor = inputs.movies[v.source_id]
            for x, y in intervals(donor, v):
                edit = v.edits.get(x)
                delta = (donor.times[x]-donor.times[v.start_frame])/v.speed
                start = start_ms+delta
                at = bisect_left(inputs.main.times, row.start_ms+delta-.001)
                if edit:
                    credit(assets[edit.asset_id], at, edit.start_frame, edit.end_frame, start, 1/edit.speed)
                else:
                    child = next((a for a in assets.values() if a.source_id == v.source_id and
                                  a.kind == "shot" and (a.start_frame, a.end_frame) == (x, y)), None)
                    if child:
                        credit(child, at, x, y, start, 1/v.speed)
        elif v:
            credit(assets[v.asset_id], row.start_frame, v.start_frame, v.end_frame, start_ms,
                   output_duration(row)/v.duration_ms)
        elif kept and kept[-1][1] == row.start_frame:
            kept[-1][1] = row.end_frame
        else:
            kept.append([row.start_frame, row.end_frame])
            shifts[row.start_frame] = start_ms-row.start_ms
    # Only the actual original media receives credit, never its unused cleaned counterpart.
    originals = {a.id for a in assets.values() if a.original and a.source_id == job.source_id
                 and any(x <= a.start_frame and y >= a.end_frame for x, y in kept)}
    nested = {child for parent in originals for child in members[parent]}
    for key in originals-nested:
        a = assets[key]
        shift = next(shifts[x] for x, y in kept if x <= a.start_frame and a.end_frame <= y)
        credit(a, a.start_frame, a.start_frame, a.end_frame, inputs.main.times[a.start_frame]+shift, 1)
