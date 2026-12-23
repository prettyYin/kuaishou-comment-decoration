"""Count feasible timelines without constructing their Cartesian product."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from app.schemas.clip_remix import Position


@dataclass
class Pick:
    row: Position
    visual: str
    origins: frozenset
    repeat: int
    pinned: bool = False
    slot: str | None = None

    @property
    def at(self):
        return self.slot or str(self.row.start_frame)


def picture(picks):
    # Retained shots are implicit. Splitting a retained group cannot bypass history.
    return {p.at: p.visual for p in picks if p.row.replacement}


def recipe(picks):
    return {p.at: [p.row.replacement.asset_id, p.row.replacement.segment]
            for p in picks if p.row.replacement}


class Space:
    """State retains only sources that can affect a later decision.

    An existing over-limit original or explicit lock may be kept. As soon as a
    new placement uses that source, the hard two-placement limit applies.
    """
    def __init__(self, groups, history):
        self.fixed = [g[0] for g in groups if len(g) == 1]
        self.groups = [g for g in groups if len(g) > 1]
        self.offset = sum(p.repeat for p in self.fixed)
        self.changed = any(p.row.replacement for p in self.fixed)
        self.future = [set() for _ in range(len(self.groups)+1)]
        for n in reversed(range(len(self.groups))):
            self.future[n] = self.future[n+1].union(*(p.origins for p in self.groups[n]))
        base = Counter(k for p in self.fixed for k in p.origins)
        self.excess = any(n > 2 for n in base.values())
        self.start = tuple(sorted((k, min(n, 3), False) for k, n in base.items() if k in self.future[0]))

        @lru_cache(None)
        def counts(n, state, changed):
            if n == len(self.groups):
                return Counter({0: 1}) if changed else Counter()
            result = Counter()
            for p in self.groups[n]:
                step = self.advance(n, state, changed, p)
                if step:
                    for us, amount in counts(*step).items():
                        result[us+p.repeat] += amount
            return result

        self.counts = counts
        self.capacity = {us+self.offset: count for us, count in counts(0, self.start, self.changed).items()}
        self.banned = set()
        for old in history:
            key = tuple(sorted(old.items()))
            if key in self.banned:
                continue
            self.banned.add(key)
            picks = self.resolve(old, visual=True)
            if picks:
                us = sum(p.repeat for p in picks)
                self.capacity[us] -= 1
        self.capacity = {u: c for u, c in sorted(self.capacity.items()) if c}

    def advance(self, n, state, changed, pick):
        used = {k: (count, added) for k, count, added in state}
        new = bool(pick.row.replacement)
        for k in pick.origins:
            count, added = used.get(k, (0, False))
            if count >= 2 and (added or new):
                return None
            used[k] = min(count+1, 3), added or new
        return (n+1, tuple(sorted((k, *v) for k, v in used.items() if k in self.future[n+1])),
                changed or new)

    def resolve(self, wanted, *, visual=False):
        picks = self.fixed.copy()
        n, state, changed = 0, self.start, self.changed
        identify = picture if visual else recipe
        for group in self.groups:
            pick = next((p for p in group if identify([p]).get(p.at) == wanted.get(p.at)), None)
            if not pick or not (step := self.advance(n, state, changed, pick)):
                return None
            n, state, changed = step
            picks.append(pick)
        if identify(picks) == wanted and (changed or not visual):
            return picks

    def taken(self, picks):
        return tuple(sorted(picture(picks).items())) in self.banned

    def generate(self, us, preferred=None):
        ordered = self.groups
        if preferred:
            ordered = [sorted(g, key=lambda p: recipe([p]).get(p.at) != preferred.get(p.at)) for g in ordered]

        def steps(n, state, changed, left, group):
            for p in group:
                step = self.advance(n, state, changed, p)
                if step and self.counts(*step).get(left-p.repeat):
                    yield p, (*step[1:], left-p.repeat)

        # Enumerate feasible sets of changed positions before a second edit at any set.
        # Equivalent prefixes with the same remaining constraints only need one visit.
        def masks(n, states, groups):
            if n == len(ordered):
                yield groups
                return
            split = {}
            for pick in ordered[n]:
                split.setdefault(bool(pick.row.replacement), []).append(pick)
            for group in split.values():
                later = {step for state in states for _, step in steps(n, *state, group)}
                if later:
                    yield from masks(n+1, later, groups+[group])

        def walk(n, state, changed, left, picks, groups):
            if n == len(self.groups):
                if changed and not left and not self.taken(picks):
                    yield picks
                return
            for p, step in steps(n, state, changed, left, groups[n]):
                yield from walk(n+1, *step, picks+[p], groups)

        start = self.start, self.changed, us-self.offset
        waiting = []
        for groups in masks(0, {start}, []):
            variants = walk(0, *start, self.fixed, groups)
            if (first := next(variants, None)) is not None:
                yield first
                waiting.append(variants)
        while waiting:
            more = []
            for variants in waiting:
                if (picks := next(variants, None)) is not None:
                    yield picks
                    more.append(variants)
            waiting = more
