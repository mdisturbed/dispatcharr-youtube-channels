"""What the plugin's actions and its background service do. No Dispatcharr imports."""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, key, load_config
from .dispatcharr import AdapterError
from .fetcher import FetchError, Upload
from .guide import write_guide_file
from .library import (MARKER, Library, LibraryError, add_video, replace_video, stored_height, prune, storage_ready,
                      sweep_partials)
from .playout import PlayoutServer
from .schedule import now_playing, programmes

GUIDE_HOURS = 48
MAX_GUIDE_ROWS = 1000          # per channel; keeps the guide small when videos are very short
GIVE_UP_AFTER = 3


class Store:
    """The state file, with a cross-process lock for changes."""

    def __init__(self, storage_dir):
        self.dir = Path(storage_dir)
        self.state_path = self.dir / "state.json"
        self.lock_path = self.dir / ".state.lock"

    def read(self) -> Library:
        lib = Library(self.state_path)
        lib.load()
        return lib

    @contextlib.contextmanager
    def txn(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                lib = self.read()
                yield lib
                lib.save()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


@dataclass
class RefreshReport:
    per_channel: dict = field(default_factory=dict)
    fetched: int = 0
    deleted: int = 0
    storage_error: str | None = None
    busy: bool = False

    def summary(self) -> str:
        if self.busy:
            return "A refresh is already running; press Status to follow it."
        if self.storage_error:
            return self.storage_error
        lines = [f"{h}: {msg}" for h, msg in self.per_channel.items()]
        return f"{self.fetched} new video(s), {self.deleted} removed. " + "; ".join(lines)


def _gb(n: float) -> str:
    return f"{round(n / 1024**3, 1):g} GB" if n >= 1024**3 / 10 else f"{n / 1024**2:.0f} MB"


def assign_numbers(specs, start_number: int, recorded: dict) -> dict:
    """handle -> channel number. Pinned numbers win, recorded numbers are kept, the rest fill up."""
    out, used = {}, set()
    for s in specs:
        if s.pinned_number is not None:
            out[s.handle] = s.pinned_number
            used.add(s.pinned_number)
    for s in specs:
        n = recorded.get(key(s.handle))
        if s.handle not in out and n is not None and n not in used:
            out[s.handle] = n
            used.add(n)
    n = start_number
    for s in specs:
        if s.handle in out:
            continue
        while n in used:
            n += 1
        out[s.handle] = n
        used.add(n)
    return out


def _plan(cfg: Config, lib: Library, adapter):
    recorded = {key(cs.handle): cs.dispatcharr.get("number") for cs in lib.channels()}
    numbers = assign_numbers(cfg.channels, cfg.start_number, recorded)
    owned = {cs.dispatcharr.get("channel_id") for cs in lib.channels()} - {None}
    clashes = adapter.number_clashes(sorted(set(numbers.values())), owned)
    wanted = {key(s.handle) for s in cfg.channels}
    dropped = [cs.handle for cs in lib.channels() if key(cs.handle) not in wanted]
    return numbers, clashes, dropped


def preview_text(cfg: Config, parse_errors, store: Store, adapter) -> str:
    try:
        lib = store.read()
    except LibraryError as exc:
        return f"Cannot read the plugin's state: {exc}"
    numbers, clashes, dropped = _plan(cfg, lib, adapter)
    lines = []
    d = cfg.storage_dir
    if d.is_dir() and not (d / MARKER).exists() and any(d.iterdir()):
        lines.append(f"PROBLEM: storage folder {d} is not empty and is not this plugin's; Apply will refuse it.")
    for s in cfg.channels:
        n = numbers[s.handle]
        if n in clashes:
            lines.append(f"PROBLEM: {s.handle} wants channel {n}, already used by '{clashes[n]}'.")
        else:
            verb = "keeps" if lib.has(s.handle) else "would get"
            lines.append(f"{s.handle} {verb} channel {n} in group '{cfg.group}'.")
    lines += [f"{h} would be removed with its stored videos (no longer in settings)." for h in dropped]
    lines += [f"PROBLEM: {e}" for e in parse_errors]
    if not cfg.channels and not dropped:
        lines.append("No YouTube channels are listed yet.")
    lines.append(f"Videos go to {d}; cap {_gb(cfg.cap_bytes)}; {cfg.keep} per channel. Nothing was changed.")
    return "\n".join(lines)


def _delete_channel_files(cfg: Config, handle: str) -> None:
    folder = cfg.storage_dir / key(handle)
    if (cfg.storage_dir / MARKER).exists() and folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)


def apply_channels(cfg: Config, parse_errors, store: Store, fetcher, adapter,
                   clock=time.time, budget: float = 35.0):
    """Create or update the Dispatcharr channels. Returns (done lines, problem lines)."""
    done, problems = [], list(parse_errors)
    err = storage_ready(cfg.storage_dir)
    if err:
        return [], [err] + problems
    try:
        lib = store.read()
    except LibraryError as exc:
        return [], [str(exc)] + problems
    numbers, clashes, dropped = _plan(cfg, lib, adapter)
    started = clock()
    for s in cfg.channels:
        n = numbers[s.handle]
        if n in clashes:
            problems.append(f"{s.handle}: channel number {n} is already used by '{clashes[n]}'")
            continue
        looked_up = clock() - started <= budget       # Dispatcharr waits 55 s for a button press
        title, avatar = None, None
        if looked_up:
            try:
                title, avatar = fetcher.channel_info(s.handle)
            except FetchError as exc:
                problems.append(f"{s.handle}: {exc.kind}: {exc}")
                continue
        try:
            with store.txn() as lib:
                cs = lib.channel(s.handle)
                was_new = not cs.dispatcharr
                cs.handle = s.handle
                if looked_up:
                    cs.title, cs.avatar_url = title, avatar
                elif not cs.title:
                    cs.title = s.handle
                try:
                    cs.dispatcharr = adapter.ensure_channel(cs, n, cfg.group, cfg.port,
                                                               guide_path(cfg))
                except AdapterError as exc:
                    if was_new:
                        lib.remove_channel(s.handle)
                    problems.append(f"{s.handle}: {exc}")
                    continue
            done.append(f"{s.handle} -> channel {n}"
                        + ("" if looked_up else " (its name is filled in on the next refresh)"))
        except Exception as exc:                      # a Dispatcharr write failed; keep going
            problems.append(f"{s.handle}: {exc}")
    for handle in dropped:
        with store.txn() as lib:
            adapter.remove_channel(lib.channel(handle).dispatcharr)
            lib.remove_channel(handle)
        _delete_channel_files(cfg, handle)
        done.append(f"{handle} removed (no longer in settings)")
    with store.txn() as lib:
        lib.enabled = bool(lib.handles())
    adapter.remove_epg_source_if_empty()
    return done, problems


def guide_path(cfg: Config) -> Path:
    return cfg.storage_dir / "guide.xml"


def _write_guides(cfg, store, adapter, now, report, log):
    lib = store.read()
    listed = [(cs, programmes(cs.items, cs.anchor, now, now + GUIDE_HOURS * 3600)[:MAX_GUIDE_ROWS])
              for cs in lib.channels() if cs.dispatcharr.get("epg_data_id")]
    try:
        write_guide_file(guide_path(cfg), [(str(cs.dispatcharr.get("number")), cs.title or cs.handle, progs)
                                           for cs, progs in listed])
    except OSError as exc:
        log(f"guide file: {exc}")
    for cs, progs in listed:
        try:
            adapter.write_guide(cs, progs, now)
        except Exception as exc:
            log(f"guide for {cs.handle}: {exc}")
            report.per_channel[cs.handle] = report.per_channel.get(cs.handle, "") + f" (guide not written: {exc})"


def _fill_in_name(cfg, store, fetcher, adapter, handle, log) -> None:
    """Apply skips the name lookup when it runs short of time; finish it here."""
    cs = store.read().channel(handle)
    if cs.title and cs.title != cs.handle:
        return
    try:
        title, avatar = fetcher.channel_info(handle)
        with store.txn() as lib:
            cs = lib.channel(handle)
            cs.title, cs.avatar_url = title, avatar
            if cs.dispatcharr.get("channel_id"):
                cs.dispatcharr = adapter.ensure_channel(cs, cs.dispatcharr.get("number"), cfg.group,
                                                        cfg.port, guide_path(cfg))
    except (FetchError, AdapterError) as exc:
        log(f"{handle}: name not filled in: {exc}")


def refresh_once(cfg: Config, store: Store, fetcher, adapter, clock=time.time, log=None,
                 progress=None) -> RefreshReport:
    """Fetch new uploads, trim storage, rewrite guides. Never raises for an expected failure."""
    log = log or (lambda msg: None)
    rep = RefreshReport()
    err = storage_ready(cfg.storage_dir)
    if err:
        rep.storage_error = err
        return rep
    with open(cfg.storage_dir / ".refresh.lock", "a+") as lock:
        try:                                          # two refreshes would fetch the same files
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            rep.busy = True
            return rep
        try:
            return _refresh_locked(cfg, store, fetcher, adapter, clock, log, progress, rep)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _refresh_locked(cfg, store, fetcher, adapter, clock, log, progress, rep) -> RefreshReport:
    try:
        lib = store.read()
    except LibraryError as exc:
        rep.storage_error = str(exc)
        return rep
    for junk in sweep_partials(cfg.storage_dir, lib):
        with contextlib.suppress(OSError):
            junk.unlink()
    wanted_keys = {key(s.handle) for s in cfg.channels}
    handles = [cs.handle for cs in lib.channels() if key(cs.handle) in wanted_keys]
    disk_stop = False
    for n, handle in enumerate(handles):
        if progress:
            progress(int(100 * n / max(1, len(handles))), f"Checking {handle}")
        if disk_stop:
            rep.per_channel[handle] = "skipped (storage problem)"
            continue
        _fill_in_name(cfg, store, fetcher, adapter, handle, log)
        try:
            uploads = fetcher.list_uploads(handle, min(200, max(cfg.keep * 2, cfg.keep + 10)))
        except FetchError as exc:
            rep.per_channel[handle] = f"{exc.kind}: {exc}"
            with store.txn() as lib:
                lib.channel(handle).last_error = f"{exc.kind}: {exc}"
            continue
        newest = [u for u in uploads if fetcher.wanted(u, cfg)][:cfg.keep]
        known = store.read().channel(handle).known_ids
        todo = [(i, u) for i, u in enumerate(newest) if u.video_id not in known]
        got, after_id, note = 0, None, ""
        for i, u in todo:
            try:
                f = fetcher.fetch(u, cfg, cfg.storage_dir / key(handle))
            except FetchError as exc:
                log(f"{handle} {u.video_id}: {exc.kind}: {exc}")
                if exc.kind == "disk":
                    disk_stop, note = True, f"disk: {exc}"
                    break
                with store.txn() as lib:
                    cs = lib.channel(handle)
                    fails = int(cs.meta.get(u.video_id, {}).get("failed", 0)) + 1
                    if fails >= GIVE_UP_AFTER:
                        cs.known_ids.add(u.video_id)
                        cs.meta.pop(u.video_id, None)
                    else:
                        cs.meta[u.video_id] = {"failed": fails}
                note = f"{exc.kind}: {exc}"
                if exc.kind in ("blocked", "tool"):
                    break                              # every other video would fail the same way
                continue
            now = clock()
            with store.txn() as lib:
                cs = lib.channel(handle)
                cs.meta.pop(u.video_id, None)
                published = f.published if f.published is not None else now - i
                if add_video(cs, f.item, now=now, published=published, size=f.size,
                             after_id=after_id, height=cfg.max_height):
                    got += 1
                    after_id = u.video_id
                gone = prune(lib, cfg.keep, cfg.cap_bytes, now)
            for path in gone:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            rep.deleted += len(gone)
        rep.fetched += got
        resized = 0
        if not disk_stop and not (note and note.split(":")[0] in ("blocked", "tool")):
            resized, rnote, disk_stop = _resize_stored(cfg, store, fetcher, handle, clock, log)
            note = note or rnote
        with store.txn() as lib:
            cs = lib.channel(handle)
            if note:
                cs.last_error = note
            else:
                cs.last_ok, cs.last_error = clock(), None
        done = ", ".join(x for x in (f"{got} new" if got or not resized else "",
                                     f"{resized} re-sized" if resized else "") if x)
        rep.per_channel[handle] = f"{done}, then {note}" if note and (got or resized) else \
            note or f"ok, {done}"
    if not disk_stop:
        now = clock()
        with store.txn() as lib:
            gone = prune(lib, cfg.keep, cfg.cap_bytes, now)
        for path in gone:
            with contextlib.suppress(OSError):
                os.unlink(path)
        rep.deleted += len(gone)
    _write_guides(cfg, store, adapter, clock(), rep, log)
    if progress:
        progress(100, "Done")
    return rep


def _resize_stored(cfg, store, fetcher, handle, clock, log):
    """Re-make stored videos whose picture size differs from the setting, so a channel ends
    up with one size throughout. Returns (how many, note, disk_stop)."""
    cs = store.read().channel(handle)
    stale = [i for i in cs.items if stored_height(cs, i.video_id) != cfg.max_height]
    done, note = 0, ""
    for it in stale:
        u = Upload(it.video_id, it.title, it.description, it.duration, False)
        try:
            f = fetcher.fetch(u, cfg, cfg.storage_dir / key(handle))
        except FetchError as exc:
            log(f"{handle} {it.video_id} (re-size): {exc.kind}: {exc}")
            note = f"{exc.kind}: {exc}"
            if exc.kind == "disk":
                return done, note, True
            if exc.kind in ("blocked", "tool"):
                break
            continue
        with store.txn() as lib:
            if replace_video(lib.channel(handle), f.item, clock(), f.size, cfg.max_height):
                done += 1
    return done, note, False


def status_text(cfg: Config, store: Store, clock=time.time) -> str:
    try:
        lib = store.read()
    except LibraryError as exc:
        return f"Cannot read the plugin's state: {exc}"
    if not lib.handles():
        return "Not set up yet. List your YouTube channels, then press Preview and Apply."
    now, lines = clock(), []
    for cs in lib.channels():
        cur = now_playing(cs.items, cs.anchor, now)
        on = cs.items[cur[0]].title if cur else "nothing yet"
        n = len(cs.items)
        line = (f"{cs.title or cs.handle} ({cs.handle}), channel {cs.dispatcharr.get('number', '?')}: "
                f"{n} video{'' if n == 1 else 's'}, {_gb(cs.size())}; on now: {on}")
        if cs.last_ok:
            line += f"; last checked {int((now - cs.last_ok) / 60)} min ago"
        if cs.last_error:
            line += f"; LAST ERROR: {cs.last_error}"
        lines.append(line)
    lines.append(f"Storage: {_gb(lib.total_bytes())} of {_gb(cfg.cap_bytes)} in {cfg.storage_dir}.")
    return "\n".join(lines)


def remove_all(cfg: Config, store: Store, adapter) -> str:
    try:
        lib = store.read()
        channels = lib.channels()
    except LibraryError:
        channels = []
    videos = sum(len(cs.items) for cs in channels)
    for cs in channels:
        adapter.remove_channel(cs.dispatcharr)
    adapter.remove_epg_source_if_empty()
    d = cfg.storage_dir
    if (d / MARKER).exists():
        shutil.rmtree(d, ignore_errors=True)
        where = f"and deleted {d}"
    else:
        where = f"and left {d} alone (it is not marked as this plugin's folder)"
    return f"Removed {len(channels)} channel(s) and {videos} stored video(s), {where}."


class _Either:
    def __init__(self, *events):
        self._events = events

    def is_set(self) -> bool:
        return any(e.is_set() for e in self._events)


def run_service(stop_event, get_settings, dispatch, log, clock=time.time,
                first_refresh_after: float = 60.0, idle_wait: float = 5.0, poll: float = 1.0,
                on_bound=None, data_dir=None) -> None:
    """The leader's long-running loop: serve streams and queue the hourly refresh."""
    while not stop_event.is_set():
        try:
            cfg, _ = load_config(get_settings() or {}, data_dir)
            store = Store(cfg.storage_dir)
            enabled = store.read().enabled
        except Exception as exc:
            log(f"service: {exc}")
            stop_event.wait(idle_wait)
            continue
        if not enabled:
            stop_event.wait(idle_wait)
            continue
        cache = {"mtime": None, "lib": None}

        def load(store=store, cache=cache):
            try:
                m = os.stat(store.state_path).st_mtime_ns
            except OSError:
                m = None
            if cache["lib"] is None or m != cache["mtime"]:
                cache["lib"], cache["mtime"] = store.read(), m
            return cache["lib"]

        srv = PlayoutServer(load, cfg.port, cfg.storage_dir / ".playout", clock=clock, log=log)
        try:
            srv.bind()
        except OSError as exc:
            log(f"service: cannot listen on 127.0.0.1:{cfg.port}: {exc}")
            stop_event.wait(30)
            continue
        if on_bound:
            on_bound(srv)
        log(f"service: playing on 127.0.0.1:{srv.port}")
        restart = threading.Event()
        state = {"next_refresh": clock() + first_refresh_after, "next_check": clock() + 15}

        def tick(cfg=cfg, state=state, restart=restart):
            now = clock()
            if now >= state["next_refresh"]:
                state["next_refresh"] = now + cfg.check_minutes * 60
                try:
                    dispatch("refresh", {})
                except Exception as exc:
                    log(f"service: could not queue refresh: {exc}")
            if now >= state["next_check"]:
                state["next_check"] = now + 15
                try:
                    new, _ = load_config(get_settings() or {}, data_dir)
                    if (new.port, new.storage_dir) != (cfg.port, cfg.storage_dir) \
                            or not Store(new.storage_dir).read().enabled:
                        restart.set()
                except Exception as exc:
                    log(f"service: {exc}")

        try:
            srv.serve_until(_Either(stop_event, restart), tick=tick, poll=poll)
        finally:
            srv.close()
