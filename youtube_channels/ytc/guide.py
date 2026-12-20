"""Writes the XMLTV file Dispatcharr reads for this plugin's guide source."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def write_guide_file(path, channels) -> None:
    """channels: list of (tvg_id, display name, [(start, end, Item), ...]). Written atomically."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="YouTube Channels">']
    for tvg_id, name, _ in channels:
        out.append(f"  <channel id={quoteattr(str(tvg_id))}><display-name>{escape(name or str(tvg_id))}"
                   f"</display-name></channel>")
    for tvg_id, _, progs in channels:
        for start, end, it in progs:
            out.append(f'  <programme start="{_stamp(start)}" stop="{_stamp(end)}" '
                       f"channel={quoteattr(str(tvg_id))}>")
            out.append(f"    <title>{escape(it.title or 'Video')}</title>")
            out.append(f"    <desc>{escape(it.description or it.title or '')}</desc>")
            out.append("  </programme>")
    out.append("</tv>")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".saving")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


def ensure_guide_file(path) -> None:
    """Make sure a valid (possibly empty) guide file exists, so the source can always be read."""
    if not Path(path).exists():
        write_guide_file(path, [])
