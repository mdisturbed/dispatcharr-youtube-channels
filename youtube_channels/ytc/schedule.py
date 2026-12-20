"""Clock maths for a looping playlist. Pure functions, no I/O."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    video_id: str
    title: str
    description: str
    duration: float
    path: str


def _playable(items):
    return [(i, it) for i, it in enumerate(items) if it.duration and it.duration > 0]


def now_playing(items, anchor: float, now: float):
    """Return (index into items, seconds into that item), or None if nothing can play."""
    live = _playable(items)
    total = sum(it.duration for _, it in live)
    if not live or total <= 0:
        return None
    pos = (now - anchor) % total
    for idx, it in live:
        if pos < it.duration:
            return idx, float(pos)
        pos -= it.duration
    idx, it = live[-1]          # float rounding at the very end of the loop
    return idx, float(it.duration)


def programmes(items, anchor: float, start: float, end: float):
    """Programmes (start, end, item) covering [start, end); the first may begin before start."""
    cur = now_playing(items, anchor, start)
    if cur is None or end <= start:
        return []
    live = _playable(items)
    order = [idx for idx, _ in live]
    k = order.index(cur[0])
    t = start - cur[1]
    out = []
    while t < end:
        it = live[k][1]
        out.append((t, t + it.duration, it))
        t += it.duration
        k = (k + 1) % len(live)
    return out


def reanchor(items_new, current_id: str, offset: float, now: float) -> float:
    """Anchor for a changed playlist so that current_id is still playing at the same offset."""
    before = 0.0
    for it in items_new:
        if it.video_id == current_id:
            return now - (before + offset)
        if it.duration and it.duration > 0:
            before += it.duration
    return now
