"""Assemble dist/youtube_channels-<version>.zip with the pinned yt-dlp and QuickJS-NG binaries."""
import hashlib
import json
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "youtube_channels"
CACHE = ROOT / "build_cache"
PINNED = {
    "yt-dlp": ("https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.12/yt-dlp",
               "64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf"),
    "qjs": ("https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-linux-x86_64",
            "85ded23b9fabe8c1644fc40a8d2bbdd71157affcbd807359c618cc717ee24d7d"),
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(name: str) -> Path:
    url, want = PINNED[name]
    dest = CACHE / name
    CACHE.mkdir(exist_ok=True)
    if not dest.exists() or sha256(dest) != want:
        print("downloading", url)
        with urllib.request.urlopen(url, timeout=180) as resp:
            dest.write_bytes(resp.read())
    got = sha256(dest)
    if got != want:
        sys.exit(f"CHECKSUM MISMATCH for {name}: expected {want}, got {got}")
    return dest


def main() -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_manifest.py")], check=True)
    version = json.loads((SRC / "plugin.json").read_text())["version"]
    out = ROOT / "dist" / f"youtube_channels-{version}.zip"
    out.parent.mkdir(exist_ok=True)
    files = [p for p in sorted(SRC.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, f"youtube_channels/{p.relative_to(SRC).as_posix()}")
        for extra in ("README.md",):
            z.write(ROOT / extra, f"youtube_channels/{extra}")
        for name in PINNED:
            info = zipfile.ZipInfo(f"youtube_channels/bin/{name}")
            info.external_attr = 0o100755 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, fetch(name).read_bytes())
    print("built", out, f"{out.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
