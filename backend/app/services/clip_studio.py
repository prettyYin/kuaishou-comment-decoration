"""Build the lock tree and the eligible picture combinations for one original."""
from collections import Counter, defaultdict

from app.schemas.clip_remix import RemixPlan, Replacement
from app.services.clip_subshots import assemble, intervals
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


def identity(v, copies):
    # Group other edits by confirmed footage, never by a visual similarity label.
    # One common reel can hold independent, disjoint scenes. Collapse other
    # edits of the same scene without collapsing the entire reel.
    tokens = tuple(dict.fromkeys((t, min([a] + [x for x, y in copies[t] if x < b and y > a]))
                                 for t, a, b in v.copies()))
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
                                 asset=v["asset_id"], segment=v["segment"], speed=v["speed"],
                                 edits=v.get("edits", {})))
    return dict(key=code(e) + (f"/{sub}" if sub else ""), name=e.data["name"], frames=bounds(main, e),
                rows=rows, job=job.id if job else None, trial=bool(job and job.result["plan"]["trial"]))


def with_opening(main, items, entries=None):
    # Resolve the visible root on the current revision. Never persist a synthetic
    # frame range which could become stale after a cut correction.
    entries = entries or remix.timeline(main)
    first = next((r for r in main.ranges if r.kind == "kol" and r.start_frame == 0), None)
    opener = (remix.clip_library.Entry("kol", first.first_shot, first.last_shot, 0, first.end_frame,
              {"name": "KOL/KOC 推荐段"}, True, [], []) if first else entries[0])
    if any(i["frames"][0] < opener.end for i in items):
        return items
    return [snapshot(main, opener), *items]


def donor_children(inputs, row):
    v = row.replacement
    if not v or v.whole:
        return []
    # A sealed movie survives catalogue changes. Fall back to the saved
    # interval rather than expanding it against a different donor revision.
    asset = inputs.assets.get(v.asset_id)
    if not asset or asset.source_id != v.source_id or inputs.sources[asset.source_id].version != v.version:
        return []
    donor = inputs.donor(match.View(asset, v.segment))
    points = [v.start_frame, *(x for x in donor.revision.cuts if v.start_frame < x < v.end_frame), v.end_frame]
    if len(points) < 3:
        return []
    def time(f):
        return row.start_ms + (donor.times[f]-donor.times[v.start_frame]) / v.speed
    return [dict(key=f"{row.start_frame}-{row.end_frame}/{a}-{b}", start_ms=time(a), end_ms=time(b),
                 slot=f"{row.start_frame}/{a}", first=1+sum(c <= a for c in donor.revision.cuts),
                 name=v.edits[a].name if a in v.edits else v.name, children=[],
                 speech=inputs.main.speech_between([time(a), time(b)]))
            for a, b in zip(points, points[1:])]


class Studio:
    def __init__(self, inputs, locks, history, trial, parent=None, *, opening_unlocked=False):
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
                                             {"name": "KOL/KOC 推荐段", "category": ["KOL/KOC推荐"]}, True, [], children)
            self.nodes[code(group)] = group
        if not opening_unlocked:
            locks = with_opening(self.main, locks, self.entries)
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
        self.evidence = defaultdict(list)
        for view in self.pool.views:
            if view.segment is None:
                for t, a, b in view.copies():
                    self.evidence[t].append((a, b))
        self.portraits = [v for v in inputs.assets.values() if v.family_key and v.origin_key]
        self.base = {str(r["start_frame"]): [r["replacement"]["asset_id"], r["replacement"]["segment"]]
                     for r in parent.result["plan"]["positions"] if r["replacement"]} if parent else {}
        if parent:
            for row in parent.result["plan"]["positions"]:
                for at, edit in (row["replacement"] or {}).get("edits", {}).items():
                    self.base[f"{row['start_frame']}/{at}"] = [edit["asset_id"], edit["segment"]]
        self.groups = []
        covered = -1
        for entry in self.entries:
            if entry.start < covered:
                continue
            lock = next((item for item in locks if item["frames"][0] == entry.start
                         and len(item["rows"]) == 1 and (a := inputs.assets.get(item["rows"][0]["asset"]))
                         and a.kind in remix.clip_library.WHOLE_NAMES), None)
            if lock:
                saved = lock["rows"][0]
                root = self.nodes[lock["key"]]
                view = match.View(inputs.assets[saved["asset"]])
                if (view.asset.kind != root.kind or saved["clip"]["asset"] != remix._asset_identity(view.asset)
                        or self.inputs.resolve(view) != saved["clip"]["files"]):
                    raise ValueError(REVIEW)
                row = remix.position(inputs, remix._target(self.main, root), view, "已固定整段音画")
                self.groups.append([Pick(row, "", frozenset(), 0, True, whole=True)])
                covered = root.end
                continue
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
        from app.services import clip_whole
        clip_whole.integrate(self)
        self.space = Space(self.groups, history)
        self.conflict = False
        if parent:
            for p in self.space.fixed:
                if p.pinned and recipe([p]).get(p.at) != self.base.get(p.at):
                    self.conflict = True
            for row in parent.result["plan"]["positions"]:
                if row["replacement"] and any(
                        p.pinned and row["start_frame"] < p.row.start_frame < row["end_frame"]
                        for p in self.space.fixed):
                    self.conflict = True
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
            if remix._asset_identity(a) != fixed["clip"]["asset"]:
                raise ValueError(REVIEW)
            partial = "/" in lock["key"]
            p = self.pick(target, v, length, "已固定子镜，其他画面须通过衔接检查" if partial else "已固定成片画面", True)
            if p.row.replacement.speed != fixed["speed"]:
                raise ValueError(REVIEW)
            clip = dict(files=self.inputs.resolve(v))
            original = p.row.replacement.model_copy(update={"edits": {
                int(at): Replacement.model_validate(edit) for at, edit in fixed.get("edits", {}).items()}})
            if original.edits:
                assemble(self.inputs, clip, original)
            if clip["files"] != fixed["clip"]["files"] or clip.get("edits") != fixed["clip"].get("edits"):
                raise ValueError(REVIEW)
            self.groups.append([p])
            if partial or original.edits:
                self.siblings(e, target, v, original, partial)
            return
        if lock:
            options = match.Matches([], "已固定原画面")
        elif target.kind in remix.clip_library.WHOLE_NAMES:
            options = match.Matches([], remix.clip_library.WHOLE_NAMES[target.kind] + "保留完整音画")
        elif target.kind == "fragment":
            options = match.Matches([], "保留短残片")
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

    def siblings(self, e, target, view, item, partial):
        # The child lock preserves its complete physical interval and inherited speed.
        # No local swaps can be inferred from a matching action alone.
        movie = self.inputs.donor(view)
        children = {(a.start_frame, a.end_frame): a for a in self.inputs.assets.values()
                    if a.source_id == item.source_id and a.kind == "shot"}
        for a, b in intervals(movie, item):
            child = children.get((a, b))
            at = f"{e.start}/{a}"
            pin = self.locks.get(f"{code(e)}/{a}-{b}")
            edit = item.edits.get(a)
            if pin:
                saved = pin["rows"][0]
                if (saved["asset"], saved["segment"], saved["speed"]) != (item.asset_id, item.segment, item.speed):
                    raise ValueError(REVIEW)
                stored = saved.get("edits", {}).get(str(a))
                edit = Replacement.model_validate(stored) if stored else None
            locked = bool(pin) or not partial
            if not child:
                if edit:
                    raise ValueError(REVIEW)
                continue
            length = round((movie.times[b]-movie.times[a]) / item.speed * self.scale/1000)
            base = repeated(match.View(child), movie, self.main, self.copies, length)
            opts = self.pool.find(match.View(child), keep=False, local=True, duration=1)
            variants = []
            for alt in opts.choices:
                if alt.asset.original and not self.trial:
                    continue
                donor = self.inputs.donor(alt)
                speed = (donor.times[alt.end]-donor.times[alt.start]) * item.speed/(movie.times[b]-movie.times[a])
                if not .8-1e-8 <= speed <= 1.2+1e-8 or match.overlap(match.View(target), alt):
                    continue
                try:
                    self.inputs.resolve(alt)
                except (KeyError, OSError, ValueError):
                    continue
                choice = self.pick(target, alt, length, "子镜衔接已核对", locked)
                choice.row.replacement.speed = round(speed, 8)
                choice.repeat -= base
                choice.slot = at
                variants.append(choice)
            if locked:
                if edit:
                    keep = next((p for p in variants if p.row.replacement == edit), None)
                    if not keep:
                        raise ValueError(REVIEW)
                    self.groups.append([keep])
            elif variants:
                variants.sort(key=lambda p: abs(p.row.replacement.speed-1))
                variants.append(Pick(remix.position(self.inputs, target, None, "保持原有衔接"),
                                     "", frozenset(), 0, slot=at))
                self.groups.append(variants)

    def pick(self, target, v, length, reason=None, pinned=False):
        row = remix.position(self.inputs, target, v, reason)
        movie = self.inputs.donor(v)
        return Pick(row, remix.digest([row.end_frame, identity(v, self.evidence)]), origins(v, movie),
                    repeated(v, movie, self.main, self.copies, length), pinned)

    def plan(self, picks):
        s = self.main.source
        rows = sorted((p.row.model_copy(deep=True) for p in picks if not p.slot), key=lambda r: r.start_frame)
        by_start = {r.start_frame: r for r in rows}
        for p in picks:
            if p.slot and p.row.replacement:
                start, child = map(int, p.slot.split("/"))
                by_start[start].replacement.edits[child] = p.row.replacement
        plan = RemixPlan(source_id=s.id, original_name=s.original_name, version=s.version,
                         has_audio=s.stream_info["has_audio"], trial=self.trial, positions=rows,
                         token="", replaced=0, status="unchanged")
        remix.summarize(plan)
        plan.has_audio = any((self.inputs.movies[r.replacement.source_id].source if r.replacement
                              and r.replacement.whole else s).stream_info["has_audio"] for r in rows)
        frozen = self.inputs.freeze(plan)
        # Unrelated catalogue additions don't invalidate a frozen choice.
        frozen.pop("catalog")
        plan.token = remix.digest([frozen, picture(picks), recipe(picks), list(self.locks.values())])
        return plan, frozen

    def limits(self):
        # Attribute the minimum reachable timeline, not the user's current manual choices.
        space = self.space
        minimum = (next(space.generate(min(space.capacity))) if space.capacity
                   else [group[-1] for group in self.groups])
        amounts = Counter()
        for pick in minimum:
            amounts[pick.row.start_frame] += pick.repeat
        result = Counter()
        for pick in minimum:
            if pick.slot or not amounts[pick.row.start_frame]:
                continue
            reason = pick.row.reason
            if pick.pinned:
                key = "已固定"
            elif pick.row.replacement:
                key = "已确认重合"
            elif "口型" in reason or "一镜到底" in reason:
                key = "口型与一镜到底"
            elif "时长" in reason:
                key = "时长"
            elif "同源" in reason:
                key = "同源"
            elif any(term in reason for term in ("暂无", "待开发者", "候选", "缺失")):
                key = "无合格素材"
            else:
                key = "其他衔接与避重限制"
            result[key] += amounts[pick.row.start_frame]
        return result

    def tree(self, result=None):
        saved = {(r.start_frame, r.end_frame): r for r in result.positions} if result else {}
        actual = {row.start_frame: row for row in result.positions if row.replacement} if result else {
            g[0].row.start_frame: g[0].row for g in self.groups
            if g[0].pinned and not g[0].slot and g[0].row.replacement}
        def node(e):
            info = dict(key=code(e), name=e.data["name"], first=e.first, last=e.last)
            if e.kind in remix.clip_library.WHOLE_NAMES:
                info["section"] = e.kind
            row = actual.get(e.start)
            if row and row.replacement.whole and row.end_frame == e.end:
                return dict(info, start_ms=row.start_ms, end_ms=row.end_ms, children=[], speech=row.replacement.speech)
            children = (donor_children(self.inputs, row) if row and row.end_frame == e.end and e.kind not in remix.clip_library.WHOLE_NAMES
                        else [node(c) for c in e.children])
            original = saved.get((e.start, e.end))
            return dict(info, start_ms=self.main.times[e.start], end_ms=self.main.times[e.end], children=children,
                        speech=original.speech if original else self.main.speech(e.start, e.end, display=True))
        roots = {r.start_frame: self.nodes[f"{r.start_frame}-{r.end_frame}"] for r in self.ranges}
        return [node(roots.get(e.start, e)) for e in self.entries
                if not any(r.start_frame < e.start < r.end_frame for r in self.ranges)]
