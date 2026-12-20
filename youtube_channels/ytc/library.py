"""State file and per-channel video lists. No Dispatcharr imports."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import key
from .schedule import Item, now_playing, reanchor

MARKER = ".youtube-channels"
MEDIA_EXT = (".ts", ".mp4", ".webm", ".mkv", ".m4a", ".mov")
PARTIAL_HINTS = (".part", ".tmp", ".ytdl")


class LibraryError(Exception):
    pass


@dataclass
class ChannelState:
    handle: str
    title: str = ""
    avatar_url: str | None = None
    items: list = field(default_factory=list)
    anchor: float = 0.0
    known_ids: set = field(default_factory=set)
    last_ok: float | None = None
    last_error: str | None = None
    dispatcharr: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)      # video_id -> {"published", "size", "added"}

    def size(self) -> int:
        return sum(int(self.meta.get(i.video_id, {}).get("size", 0)) for i in self.items)


class Library:
    def __init__(self, state_path):
        self.state_path = Path(state_path)
        self.enabled = False
        self._channels: dict = {}

    def load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            channels = {}
            for k, c in data.get("channels", {}).items():
                channels[k] = ChannelState(
                    handle=c["handle"], title=c.get("title", ""), avatar_url=c.get("avatar_url"),
                    items=[Item(**i) for i in c.get("items", [])], anchor=float(c.get("anchor", 0.0)),
                    known_ids=set(c.get("known_ids", [])), last_ok=c.get("last_ok"),
                    last_error=c.get("last_error"), dispatcharr=dict(c.get("dispatcharr", {})),
                    meta=dict(c.get("meta", {})))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise LibraryError(f"state file {self.state_path} is damaged: {exc}") from exc
        self._channels = channels
        self.enabled = bool(data.get("enabled", False))

    def save(self) -> None:
        data = {"version": 1, "enabled": self.enabled, "channels": {}}
        for k, c in self._channels.items():
            d = asdict(c)
            d["known_ids"] = sorted(c.known_ids)
            data["channels"][k] = d
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".saving")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    def channel(self, handle: str) -> ChannelState:
        k = key(handle)
        if k not in self._channels:
            self._channels[k] = ChannelState(handle=handle)
        return self._channels[k]

    def has(self, handle: str) -> bool:
        return key(handle) in self._channels

    def handles(self) -> list:
        return [c.handle for c in self._channels.values()]

    def channels(self) -> list:
        return list(self._channels.values())

    def remove_channel(self, handle: str) -> None:
        self._channels.pop(key(handle), None)

    def total_bytes(self) -> int:
        return sum(c.size() for c in self._channels.values())


LEGACY_HEIGHT = 720        # files stored before the size was recorded


def stored_height(cs: ChannelState, video_id: str) -> int:
    return int(cs.meta.get(video_id, {}).get("height") or LEGACY_HEIGHT)


def replace_video(cs: ChannelState, item: Item, now: float, size: int, height: int) -> bool:
    """Swap in a re-made copy of a stored video, keeping its place and what is on air."""
    ids = [i.video_id for i in cs.items]
    if item.video_id not in ids:
        return False
    cur = now_playing(cs.items, cs.anchor, now)
    cur_id, off = (ids[cur[0]], cur[1]) if cur else (None, 0.0)
    cs.items[ids.index(item.video_id)] = item
    m = cs.meta.setdefault(item.video_id, {})
    m["size"], m["height"] = int(size), int(height)
    if cur_id:
        off = min(off, max(0.0, item.duration - 0.001)) if cur_id == item.video_id else off
        cs.anchor = reanchor(cs.items, cur_id, off, now)
    return True


def add_video(cs: ChannelState, item: Item, now: float, published: float | None = None,
              size: int = 0, after_id: str | None = None, height: int = LEGACY_HEIGHT) -> bool:
    """Insert item after after_id (or after the video on air). Returns False if already known."""
    if item.video_id in cs.known_ids:
        return False
    cur = now_playing(cs.items, cs.anchor, now)
    ids = [i.video_id for i in cs.items]
    if after_id in ids:
        pos = ids.index(after_id) + 1
    elif cur is not None:
        pos = cur[0] + 1
    else:
        pos = len(cs.items)
    cs.items.insert(pos, item)
    cs.known_ids.add(item.video_id)
    cs.meta[item.video_id] = {"published": published, "size": int(size), "added": now,
                              "height": int(height)}
    if cur is None:
        cs.anchor = now
    else:
        cs.anchor = reanchor(cs.items, ids[cur[0]], cur[1], now)
    return True


def _age(cs: ChannelState, it: Item) -> float:
    m = cs.meta.get(it.video_id, {})
    pub = m.get("published")
    return float(pub if pub is not None else m.get("added") or 0.0)


def _removable(cs: ChannelState, now: float):
    """Oldest item that is neither on air nor the channel's last one, or None."""
    if len(cs.items) <= 1:
        return None
    cur = now_playing(cs.items, cs.anchor, now)
    on_air = cs.items[cur[0]].video_id if cur else None
    cands = [i for i in cs.items if i.video_id != on_air]
    return min(cands, key=lambda i: _age(cs, i)) if cands else None


def _drop(cs: ChannelState, it: Item, now: float) -> str:
    cur = now_playing(cs.items, cs.anchor, now)
    cur_id, off = (cs.items[cur[0]].video_id, cur[1]) if cur else (None, 0.0)
    cs.items = [i for i in cs.items if i.video_id != it.video_id]
    cs.meta.pop(it.video_id, None)
    if cur_id:
        cs.anchor = reanchor(cs.items, cur_id, off, now)
    return it.path


def prune(lib: Library, keep: int, cap_bytes: int, now: float) -> list:
    """Trim each channel to keep, then trim oldest-first across channels to the cap.

    Returns the file paths to delete. Never drops the video on air or a channel's last video.
    """
    gone = []
    for cs in lib.channels():
        while len(cs.items) > keep:
            it = _removable(cs, now)
            if it is None:
                break
            gone.append(_drop(cs, it, now))
    while lib.total_bytes() > cap_bytes:
        best = None
        for cs in lib.channels():
            it = _removable(cs, now)
            if it is not None and (best is None or _age(cs, it) < _age(best[0], best[1])):
                best = (cs, it)
        if best is None:
            break
        gone.append(_drop(best[0], best[1], now))
    return gone


def storage_ready(storage_dir) -> str | None:
    """Make sure the storage folder is ours to use. Returns an error message or None."""
    d = Path(storage_dir)
    try:
        d.mkdir(parents=True, exist_ok=True)
        if (d / MARKER).exists():
            return None
        others = [p.name for p in d.iterdir()]
        if others:
            return (f"storage folder {d} is not empty and was not created by this plugin "
                    f"(found {others[0]!r}); choose an empty folder")
        (d / MARKER).write_text("Created by the YouTube Channels plugin. Files here are managed by it.\n")
        return None
    except OSError as exc:
        return f"cannot use storage folder {d}: {exc.strerror or exc}"


def sweep_partials(storage_dir, lib: Library) -> list:
    """Half-fetched and unreferenced media files under the storage folder."""
    d = Path(storage_dir)
    wanted = {os.path.abspath(i.path) for cs in lib.channels() for i in cs.items}
    out = []
    if not d.is_dir():
        return out
    for p in sorted(d.rglob("*")):
        if not p.is_file() or p.name in (MARKER, lib.state_path.name) or ".playout" in p.parts:
            continue
        name = p.name.lower()
        partial = any(h in name for h in PARTIAL_HINTS)
        media = name.endswith(MEDIA_EXT)
        if partial or (media and os.path.abspath(p) not in wanted):
            out.append(p)
    return out
