"""Build the lock tree and the eligible picture combinations for one original."""
from collections import Counter, defaultdict

from app.schemas.clip_remix import RemixPlan
from app.services import clip_candidates as match, clip_remix as remix
from app.services.clip_combinations import Pick, Space, picture, recipe

REVIEW = "固定画面、切点或素材已变化，请复核固定项"
LIMIT = "同源已达两次，保留原画面"


def code(e):
    return f"{e.start}-{e.end}"


def walk(entries):
    for e in entries:
        yield e
        yield from walk(e.children)


def identity(v):
    # Group other edits by confirmed footage, never by a visual similarity label.
    tokens = tuple(dict.fromkeys(t for t, _, _ in v.copies()))
    if tokens:
        return ["copies", *tokens]
    a = v.asset
    return [a.source_id, a.start_frame, a.end_frame]


def origins(v, movie):
    if v.asset.origin_key:
        return frozenset(["portrait/" + v.asset.origin_key])
    tokens = {"copy/" + t for t, _, _ in v.copies()}
    # An unlabelled shot shared by a group and a standalone cut is one physical source.
    bounds = [0, *movie.revision.cuts, len(movie.times)-1]
    tokens.update(f"{movie.source.id}/{a}" for a, b in zip(bounds, bounds[1:])
                  if v.start < b and v.end > a)
    return frozenset(tokens)


def repeated(v, movie, original, copies, length):
    if movie.source.id == original.source.id:
        return length
    spans = []
    for item in v.profile.get("copies", []):
        delta = item["offset"] - item["start"]
        for a, b in copies.get(item["token"], []):
            x, y = max(v.start, item["start"], a-delta), min(v.end, item["end"], b-delta)
            if x < y:
                spans.append((x, y))
    last, ms = v.start, 0
    for x, y in sorted(spans):
        if y > last:
            ms += movie.times[y] - movie.times[max(last, x)]
            last = y
    return round(length * ms / (movie.times[v.end]-movie.times[v.start]))


def bounds(main, e):
    return [e.start, *(f for f in main.revision.cuts if e.start < f < e.end), e.end]


def snapshot(main, e, job=None, sub=None):
    rows = []
    if job:
        for r in job.result["plan"]["positions"]:
            if r["start_frame"] >= e.end or r["end_frame"] <= e.start:
                continue
            if r["start_frame"] < e.start or r["end_frame"] > e.end:
                raise ValueError(REVIEW)
            if v := r["replacement"]:
                clip = next(c for c in job.result["inputs"]["clips"] if c["at"] == r["start_frame"])
                rows.append(dict(start=r["start_frame"], end=r["end_frame"], clip=clip,
                                 asset=v["asset_id"], segment=v["segment"], speed=v["speed"]))
    return dict(key=code(e) + (f"/{sub}" if sub else ""), name=e.data["name"], frames=bounds(main, e),
                rows=rows, job=job.id if job else None, trial=bool(job and job.result["plan"]["trial"]))


def donor_children(inputs, row):
    v = row.replacement
    if not v:
        return []
    donor = inputs.donor(match.View(inputs.assets[v.asset_id], v.segment))
    points = [v.start_frame, *(x for x in donor.revision.cuts if v.start_frame < x < v.end_frame), v.end_frame]
    if len(points) < 3:
        return []
    def time(f):
        return row.start_ms + (donor.times[f]-donor.times[v.start_frame]) / v.speed
    return [dict(key=f"{row.start_frame}-{row.end_frame}/{a}-{b}", start_ms=time(a), end_ms=time(b),
                 first=1+sum(c <= a for c in donor.revision.cuts), name=v.name, children=[])
            for a, b in zip(points, points[1:])]


class Studio:
    def __init__(self, inputs, locks, history, trial, parent=None):
        self.inputs, self.main, self.trial = inputs, inputs.main, trial
        info = remix.clip_engine._load_index(remix.media_path(self.main.source.work_key))
        denominator = info["time_base"][1]
        self.scale = denominator * max(1, 1_000_000 // denominator)
        self.entries = remix.timeline(self.main)
        self.nodes = {code(e): e for e in walk(self.entries)}
        self.ranges = [r for r in self.main.ranges if r.kind == "kol"]
        for r in self.ranges:
            children = [e for e in self.entries if r.start_frame <= e.start and e.end <= r.end_frame]
            group = remix.clip_library.Entry("kol", r.first_shot, r.last_shot, r.start_frame, r.end_frame,
                                             {"name": "KOL/KOC 推荐段"}, True, [], children)
            self.nodes[code(group)] = group
        self.locks = {item["key"]: item for item in locks}
        for key, item in self.locks.items():
            e = self.nodes.get(key.split("/")[0])
            if not e or bounds(self.main, e) != item["frames"]:
                raise ValueError(REVIEW)
        self.copies = defaultdict(list)
        for e in walk(self.entries):
            for t, a, b in match.View(remix._target(self.main, e)).copies():
                self.copies[t].append((a, b))
        self.pool = match.Pool(inputs.assets.values())
        self.portraits = [v for v in inputs.assets.values() if v.family_key and v.origin_key]
        self.base = {str(r["start_frame"]): [r["replacement"]["asset_id"], r["replacement"]["segment"]]
                     for r in parent.result["plan"]["positions"] if r["replacement"]} if parent else {}
        self.groups = []
        for entry in self.entries:
            self.add(entry)
        # Fixed pictures win. Reused origins are a fallback only when there is no fresh choice.
        occupied = Counter(k for group in self.groups for k in group[-1].origins)
        mandatory = Counter(k for group in self.groups if len(group) == 1 for k in group[0].origins)
        for group in self.groups:
            if len(group) == 1:
                continue
            kept = group[-1]
            options = [p for p in group[:-1] if all(mandatory[k] < 2 for k in p.origins)]
            fresh = [p for p in options if not any(occupied[k] for k in p.origins)]
            valid = fresh or sorted(options, key=lambda p: p.repeat)
            if not valid:
                kept.row.reason = LIMIT
            # Consolidate confirmed edits before counting; retain the chosen parent's edit.
            valid.sort(key=lambda p: self.base.get(p.at) != recipe([p])[p.at])
            unique = {}
            for p in valid:
                unique.setdefault(p.visual, p)
            group[:] = [*unique.values(), kept]
        self.space = Space(self.groups, history)
        self.total = round(self.main.times[-1]*self.scale/1000)

    def add(self, e, local=False):
        containing = [item for item in self.locks.values()
                      if item["frames"][0] <= e.start and item["frames"][-1] >= e.end]
        lock = max(containing, key=lambda t: (len(t["frames"]), "/" not in t["key"]), default=None)
        fixed = next((v for v in lock["rows"] if v["start"] <= e.start < v["end"]), None) if lock else None
        split = (any(e.start <= t["frames"][0] and t["frames"][-1] <= e.end
                     for t in self.locks.values()) if not lock else
                 any(e.start <= r["start"] < e.end and (r["start"], r["end"]) != (e.start, e.end)
                     for r in lock["rows"]))
        if e.children and split:
            for child in e.children:
                self.add(child, True)
            return
        target = remix._target(self.main, e)
        view = match.View(target)
        duration = self.main.times[e.end]-self.main.times[e.start]
        length = round(duration*self.scale/1000)
        if fixed:
            a = self.inputs.assets.get(fixed["asset"])
            if not a or (a.original and not self.trial) or (fixed["start"], fixed["end"]) != (e.start, e.end):
                raise ValueError(REVIEW)
            v = match.View(a, fixed["segment"])
            if (remix._asset_identity(a) != fixed["clip"]["asset"] or
                    self.inputs.resolve(v) != fixed["clip"]["files"]):
                raise ValueError(REVIEW)
            p = self.pick(target, v, length, "已固定成片画面", True)
            if p.row.replacement.speed != fixed["speed"]:
                raise ValueError(REVIEW)
            self.groups.append([p])
            return
        if lock:
            options = match.Matches([], "已固定原画面")
        elif target.kind in ("one_take", "fragment"):
            options = match.Matches([], "一镜到底保留完整音画" if target.kind == "one_take" else "保留短残片")
        elif target.family_key:
            views = [match.View(a) for a in self.portraits
                     if target.origin_key and a.subtype == target.subtype and a.family_key != target.family_key
                     and not match.overlap(view, match.View(a))]
            options = match.Matches(views, "暂无来源已确认的同类妆造")
        else:
            options = self.pool.find(view, keep=False, local=local or bool(view.profile.get("scene")), duration=1)
        options = remix._eligible(self.inputs, target, options, self.trial)
        options.choices.sort(key=lambda v: (abs(self.inputs.donor(v).times[v.end] -
                             self.inputs.donor(v).times[v.start] - duration), v.asset.usage_count))
        choices = [self.pick(target, v, length) for v in options.choices]
        row = remix.position(self.inputs, target, None, options.reason or "保留原画面")
        choices.append(Pick(row, "", origins(view, self.main), length, bool(lock)))
        self.groups.append(choices)

    def pick(self, target, v, length, reason=None, pinned=False):
        row = remix.position(self.inputs, target, v, reason)
        movie = self.inputs.donor(v)
        return Pick(row, remix.digest([row.end_frame, identity(v)]), origins(v, movie),
                    repeated(v, movie, self.main, self.copies, length), pinned)

    def plan(self, picks):
        s = self.main.source
        rows = sorted((p.row for p in picks), key=lambda r: r.start_frame)
        plan = RemixPlan(source_id=s.id, original_name=s.original_name, version=s.version,
                         has_audio=s.stream_info["has_audio"], trial=self.trial, positions=rows,
                         token="", replaced=0, status="unchanged")
        remix.summarize(plan)
        frozen = self.inputs.freeze(plan)
        # Unrelated catalogue additions don't invalidate a frozen choice.
        frozen.pop("catalog")
        plan.token = remix.digest([frozen, picture(picks), recipe(picks), list(self.locks.values())])
        return plan, frozen

    def tree(self, result=None):
        actual = {row.start_frame: row for row in result.positions if row.replacement} if result else {}
        def node(e):
            row = actual.get(e.start)
            children = (donor_children(self.inputs, row) if row and row.end_frame == e.end and e.kind != "kol"
                        else [node(c) for c in e.children])
            return dict(key=code(e), start_ms=self.main.times[e.start], end_ms=self.main.times[e.end],
                        name=e.data["name"], first=e.first, last=e.last, children=children)
        roots = {r.start_frame: self.nodes[f"{r.start_frame}-{r.end_frame}"] for r in self.ranges}
        return [node(roots.get(e.start, e)) for e in self.entries
                if not any(r.start_frame < e.start < r.end_frame for r in self.ranges)]
