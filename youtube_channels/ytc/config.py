"""Settings parsing. No Dispatcharr imports."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{1,60}$")
URL_RE = re.compile(r"^https?://(?:www\.|m\.)?youtube\.com/(@[A-Za-z0-9._-]{1,60})(?:/[^=\s]*)?$", re.I)
HEIGHTS = (480, 720, 1080, 1440, 2160)
MARKER = ".youtube-channels"                    # file that marks a folder as this plugin's
LEGACY_STORAGE = Path("/data/youtube-channels")  # the default before 0.3.1
LIBRARY_SUBDIR = "library"                      # videos and state inside Dispatcharr's data_dir


@dataclass(frozen=True)
class ChannelSpec:
    handle: str
    pinned_number: int | None


@dataclass(frozen=True)
class Config:
    channels: list
    group: str
    start_number: int
    keep: int
    max_height: int
    cap_bytes: int
    skip_shorts: bool
    max_seconds: int
    check_minutes: int
    storage_dir: Path
    port: int


def key(handle: str) -> str:
    """Stable lower-case key for a handle, without the @ (used in URLs and state)."""
    return handle.lstrip("@").lower()


def parse_channel_lines(text: str):
    specs, errs, seen = [], [], set()
    for raw in (text or "").replace(",", "\n").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        left, sep, right = line.rpartition("=")
        name, num = (left, right) if sep and not right.startswith("@") and "/" not in right else (line, "")
        name = name.strip()
        m = URL_RE.match(name)
        if m:
            name = m.group(1)
        if not HANDLE_RE.match(name):
            errs.append(f"'{line}': not a YouTube handle (expected @name or @name=number)")
            continue
        pinned = None
        if sep and num != "":
            if not num.strip().isdigit() or int(num) < 1:
                errs.append(f"'{line}': channel number must be a whole number")
                continue
            pinned = int(num)
        if key(name) in seen:
            errs.append(f"'{line}': {name} is listed more than once")
            continue
        seen.add(key(name))
        specs.append(ChannelSpec(name, pinned))
    return specs, errs


def _num(settings, name, default, lo, hi, errs):
    raw = settings.get(name, default)
    if raw is None or raw == "":
        return default
    try:
        val = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        errs.append(f"{name}: '{raw}' is not a number; using {default}")
        return default
    if val < lo or val > hi:
        clamped = min(max(val, lo), hi)
        errs.append(f"{name}: {val} is outside {lo} to {hi}; using {clamped}")
        return clamped
    return val


def _bool(raw, default):
    if isinstance(raw, bool):
        return raw
    if raw is None or raw == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def resolve_storage(setting, data_dir=None, legacy=None) -> Path:
    """Where videos and state live.

    A folder entered in settings always wins. Left empty, an install that already stores
    videos in the old default folder keeps using it, so nothing is lost or moved; otherwise
    the plugin uses a folder inside Dispatcharr's own data directory for this plugin.
    """
    chosen = str(setting or "").strip()
    if chosen:
        return Path(chosen)
    legacy = Path(legacy) if legacy is not None else LEGACY_STORAGE
    if (legacy / MARKER).exists():
        return legacy
    if data_dir:
        return Path(data_dir) / LIBRARY_SUBDIR
    return legacy


def load_config(settings: dict, data_dir=None, legacy=None):
    settings = settings or {}
    errs: list = []
    channels, ch_errs = parse_channel_lines(str(settings.get("channels") or ""))
    errs.extend(ch_errs)
    height = _num(settings, "max_height", 720, 0, 100000, errs)
    if height not in HEIGHTS:
        errs.append(f"max_height: {height} is not one of {HEIGHTS}; using 720")
        height = 720
    cfg = Config(
        channels=channels,
        group=(str(settings.get("group") or "").strip() or "YouTube"),
        start_number=_num(settings, "start_number", 3000, 1, 99999, errs),
        keep=_num(settings, "keep", 20, 1, 200, errs),
        max_height=height,
        cap_bytes=_num(settings, "cap_gb", 50, 1, 2000, errs) * 1024**3,
        skip_shorts=_bool(settings.get("skip_shorts"), True),
        max_seconds=_num(settings, "max_hours", 4, 1, 24, errs) * 3600,
        check_minutes=_num(settings, "check_minutes", 60, 15, 1440, errs),
        storage_dir=resolve_storage(settings.get("storage_dir"), data_dir, legacy),
        port=_num(settings, "port", 8799, 1024, 65535, errs),
    )
    return cfg, errs
