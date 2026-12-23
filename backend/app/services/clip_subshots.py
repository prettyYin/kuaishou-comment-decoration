"""A locked multi-shot donor stays on its original clock, including untouched frames."""
from app.services import clip_candidates as match, clip_remix as remix


def intervals(movie, item):
    cuts = [item.start_frame, *(c for c in movie.revision.cuts if item.start_frame < c < item.end_frame),
            item.end_frame]
    return list(zip(cuts, cuts[1:]))


def assemble(inputs, clip, item):
    """Substitute complete shots, without a second encode or any donor audio."""
    base = inputs.donor(match.View(inputs.assets[item.asset_id], item.segment))
    times = base.times
    files, edits = [], {}
    for a, b in intervals(base, item):
        edit = item.edits.get(a)
        if not edit:
            for part in clip["files"]:
                x, y = max(a, part["start"]), min(b, part["end"])
                if x < y:
                    files.append(dict(part, start=x, end=y, offset_ms=times[x]-times[item.start_frame]))
            continue
        view = match.View(inputs.assets[edit.asset_id], edit.segment)
        donor = inputs.donor(view)
        duration = donor.times[view.end]-donor.times[view.start]
        ratio = duration/(times[b]-times[a])
        if (edit.edits or (edit.source_id, edit.start_frame, edit.end_frame) !=
                (donor.source.id, view.start, view.end) or not .8-1e-8 <= edit.speed <= 1.2+1e-8
                or abs(edit.speed-ratio*item.speed) > 1e-6):
            raise ValueError(remix.STALE)
        edits[str(a)] = remix._asset_identity(view.asset)
        for part in inputs.resolve(view):
            files.append(dict(part, offset_ms=times[a]-times[item.start_frame]+part["offset_ms"]/ratio,
                              stretch=1/ratio))
    if len(edits) != len(item.edits):
        raise ValueError(remix.STALE)
    clip.update(files=files, edits=edits)
