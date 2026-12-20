"""Write youtube_channels/plugin.json from the Plugin class so the two never drift."""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "youtube_channels"
sys.path.insert(0, str(root))
from plugin import Plugin  # noqa: E402

manifest = {
    "manifest_version": 1,
    "name": Plugin.name,
    "version": Plugin.version,
    "description": Plugin.description,
    "author": Plugin.author,
    "license": "MIT",
    "min_dispatcharr_version": "v0.34.0",
    "capabilities": Plugin.capabilities,
    "fields": Plugin.fields,
    "actions": Plugin.actions,
}
(root / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print("wrote", root / "plugin.json")
