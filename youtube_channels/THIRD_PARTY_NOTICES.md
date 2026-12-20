# Third-party notices

This plugin bundles two unmodified executables in `bin/`:

- **yt-dlp** 2026.12.12 (https://github.com/yt-dlp/yt-dlp). The yt-dlp source is released under the Unlicense; its release binaries can include components under other licenses, listed in that project's repository.
- **QuickJS-NG** 0.18.0, `qjs` (https://github.com/quickjs-ng/quickjs). MIT License. Used by yt-dlp as its JavaScript runtime.

Both are downloaded from the projects' official GitHub releases at build time and checked against SHA-256 values pinned in `scripts/build_zip.py`.
