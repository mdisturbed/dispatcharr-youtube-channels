"""yt-dlp and ffmpeg command building and running. No Dispatcharr imports."""
from __future__ import annotations

import errno
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .schedule import Item

FPS = 30
WIDTHS = {480: 854, 720: 1280, 1080: 1920, 1440: 2560, 2160: 3840}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class FetchError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Upload:
    video_id: str
    title: str
    description: str
    duration: float | None
    is_live: bool


@dataclass(frozen=True)
class Fetched:
    item: Item
    published: float | None
    size: int


def convert_args(src: str, dst: str, height: int) -> list:
    """ffmpeg arguments that turn any input into the one profile every stored file shares."""
    width = WIDTHS.get(height) or (height * 16 // 9 // 2 * 2)
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
          f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}")
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src,
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "160k",
            "-f", "mpegts", dst]


def _classify(text: str) -> str:
    t = (text or "").lower()
    if "sign in to confirm" in t or "confirm you" in t and "bot" in t:
        return "blocked"
    if "no space left" in t:
        return "disk"
    if "does not exist" in t or "http error 404" in t or "not found" in t:
        return "not_found"
    return "other"


def runnable_copy(src: Path, tools_dir):
    """Return a runnable copy of a bundled program in the plugin's data folder, or None.

    The code folder is treated as read-only and Dispatcharr's ZIP import does not keep the
    executable bit, so the program is copied to tools_dir and made executable there. The
    copy is refreshed whenever the bundled file changes (for example after an upgrade).
    """
    src = Path(src)
    if tools_dir is None or not src.is_file():
        return None
    dst = Path(tools_dir) / src.name
    try:
        with open(src, "rb") as fh:
            data = fh.read()
        current = None
        if dst.is_file():
            with open(dst, "rb") as fh:
                current = fh.read()
        if current != data:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(f"{dst.name}.{os.getpid()}.new")
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.chmod(tmp, 0o755)
            os.replace(tmp, dst)
        elif not os.access(dst, os.X_OK):
            os.chmod(dst, 0o755)
        return dst
    except OSError:
        return None


class Fetcher:
    def __init__(self, bin_dir, run=subprocess.run, tools_dir=None):
        self.bin_dir = Path(bin_dir)
        self._run = run
        self.ytdlp = self.bin_dir / "yt-dlp"            # run by Python, so it needs no permissions
        self.qjs = runnable_copy(self.bin_dir / "qjs", tools_dir)

    def _ytdlp_base(self) -> list:
        cmd = [sys.executable or "python3", str(self.ytdlp), "--no-warnings", "--no-progress"]
        if self.qjs is not None:
            cmd += ["--js-runtimes", f"quickjs:{self.qjs}"]
        return cmd

    def _call(self, args: list, timeout: float, what: str) -> str:
        try:
            res = self._run(args, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise FetchError("tool", f"{what}: program not found ({exc})") from exc
        except subprocess.TimeoutExpired as exc:
            raise FetchError("other", f"{what}: timed out after {int(timeout)} s") from exc
        except OSError as exc:
            kind = "disk" if exc.errno == errno.ENOSPC else "other"
            raise FetchError(kind, f"{what}: {exc.strerror or exc}") from exc
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            last = err.splitlines()[-1] if err else f"exit code {res.returncode}"
            raise FetchError(_classify(err), f"{what}: {last[:300]}")
        return res.stdout or ""

    def channel_info(self, handle: str):
        out = self._call(self._ytdlp_base() + ["--flat-playlist", "--playlist-end", "1",
                                               "--dump-single-json",
                                               f"https://www.youtube.com/{handle}/videos"],
                         25, f"reading {handle}")
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise FetchError("other", f"reading {handle}: unreadable answer") from exc
        title = data.get("channel") or data.get("uploader") or data.get("title") or handle
        thumbs = [t for t in (data.get("thumbnails") or []) if t.get("url")]
        avatar = next((t["url"] for t in thumbs if "avatar" in str(t.get("id", ""))), None)
        return str(title), avatar

    def list_uploads(self, handle: str, limit: int) -> list:
        out = self._call(self._ytdlp_base() + ["--flat-playlist", "--playlist-end", str(limit),
                                               "--dump-json",
                                               f"https://www.youtube.com/{handle}/videos"],
                         120, f"listing {handle}")
        ups = []
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                v = json.loads(line)
            except ValueError:
                continue
            if not ID_RE.match(str(v.get("id") or "")):   # ids become file names
                continue
            dur = v.get("duration")
            ups.append(Upload(str(v["id"]), str(v.get("title") or v["id"]),
                              str(v.get("description") or ""),
                              float(dur) if isinstance(dur, (int, float)) else None,
                              v.get("live_status") in ("is_live", "is_upcoming")
                              or bool(v.get("is_live"))))
        return ups

    def wanted(self, u: Upload, cfg: Config) -> bool:
        if u.is_live or u.duration is None:
            return False
        if cfg.skip_shorts and u.duration < 90:
            return False
        return u.duration <= cfg.max_seconds

    def fetch(self, u: Upload, cfg: Config, dest_dir) -> Fetched:
        dest = Path(dest_dir)
        part, tmp, final = dest / f"{u.video_id}.part.mp4", dest / f"{u.video_id}.ts.tmp", dest / f"{u.video_id}.ts"
        had_copy = final.exists()          # a re-fetch must not lose the copy already stored
        try:
            try:
                dest.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise FetchError("disk" if exc.errno == errno.ENOSPC else "other",
                                 f"cannot create {dest}: {exc.strerror or exc}") from exc
            out = self._call(self._ytdlp_base() + [
                "--no-playlist", "--no-simulate", "--print", "after_move:%(timestamp)s",
                "-S", f"res:{cfg.max_height}", "--merge-output-format", "mp4",
                "-o", str(part), f"https://www.youtube.com/watch?v={u.video_id}"],
                3600, f"downloading {u.video_id}")
            published = None
            for line in reversed(out.strip().splitlines()):
                try:
                    published = float(line.strip())
                    break
                except ValueError:
                    continue
            self._call(convert_args(str(part), str(tmp), cfg.max_height),
                       max(600.0, 4 * (u.duration or 0)), f"converting {u.video_id}")
            dur_out = self._call(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                  "-of", "csv=p=0", str(tmp)], 120, f"measuring {u.video_id}")
            try:
                duration = float(dur_out.strip().splitlines()[0])
            except (ValueError, IndexError) as exc:
                raise FetchError("other", f"measuring {u.video_id}: no duration") from exc
            if duration <= 0:
                raise FetchError("other", f"measuring {u.video_id}: empty file")
            try:
                size = os.path.getsize(tmp)
                os.replace(tmp, final)
            except OSError as exc:
                raise FetchError("disk" if exc.errno == errno.ENOSPC else "other",
                                 f"storing {u.video_id}: {exc.strerror or exc}") from exc
            return Fetched(Item(u.video_id, u.title, u.description, duration, str(final)), published, size)
        except FetchError:
            self._cleanup(dest, u.video_id, keep=final if had_copy else None)
            raise
        finally:
            self._cleanup(dest, u.video_id, keep=final)

    @staticmethod
    def _cleanup(dest: Path, video_id: str, keep) -> None:
        if not dest.is_dir():
            return
        for p in dest.iterdir():
            if p.name.startswith(video_id + ".") and p != keep:
                try:
                    p.unlink()
                except OSError:
                    pass
