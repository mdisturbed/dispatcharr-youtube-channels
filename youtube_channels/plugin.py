"""YouTube Channels: turns YouTube channels into TV-style Dispatcharr channels.

Nothing is started when this class is built: Dispatcharr builds it in every process. The
long-running part (local playback and the hourly check) starts in on_leader_acquired.
"""
from __future__ import annotations

from pathlib import Path

try:                                    # inside Dispatcharr this file is <package>.plugin
    from .ytc.config import load_config
    from .ytc.dispatcharr import Adapter
    from .ytc.fetcher import Fetcher
    from .ytc.service import (Store, apply_channels, preview_text, refresh_once, remove_all,
                              run_service, status_text)
except ImportError:                     # run directly by the tests
    from ytc.config import load_config
    from ytc.dispatcharr import Adapter
    from ytc.fetcher import Fetcher
    from ytc.service import (Store, apply_channels, preview_text, refresh_once, remove_all,
                             run_service, status_text)


class Plugin:
    name = "YouTube Channels"
    version = "0.3.2"
    description = ("Turns each listed YouTube channel into a TV-style channel that loops its "
                   "newest videos from files stored on this server, with guide data.")
    author = "mdisturbed"

    fields = [
        {"id": "about", "label": "How it works", "type": "info",
         "description": ("List YouTube channels, press Preview, then Apply. Videos are fetched "
                         "and stored on this server; each channel plays them back to back. "
                         "Only channels this plugin created are ever changed or removed.")},
        {"id": "channels", "label": "YouTube channels", "type": "text", "default": "",
         "help_text": "One per line: @handle, or @handle=3005 to pin a channel number."},
        {"id": "group", "label": "Channel group", "type": "string", "default": "YouTube"},
        {"id": "start_number", "label": "Starting channel number", "type": "number", "default": 3000},
        {"id": "keep", "label": "Videos kept per channel", "type": "number", "default": 20,
         "help_text": "Newest first. Older videos are removed as new ones arrive."},
        {"id": "max_height", "label": "Maximum resolution", "type": "select", "default": "720",
         "options": [{"value": "480", "label": "480p"}, {"value": "720", "label": "720p"},
                     {"value": "1080", "label": "1080p"}, {"value": "1440", "label": "1440p"},
                     {"value": "2160", "label": "2160p (4K)"}],
         "help_text": "Picture size fetched, stored and played. Every video on a channel is "
                      "stored at this size so they join cleanly; changing it re-fetches stored "
                      "videos on the next refresh. Larger sizes take more space and time."},
        {"id": "cap_gb", "label": "Total storage cap (GB)", "type": "number", "default": 50},
        {"id": "skip_shorts", "label": "Skip Shorts (under 90 seconds)", "type": "boolean", "default": True},
        {"id": "max_hours", "label": "Longest video to fetch (hours)", "type": "number", "default": 4},
        {"id": "check_minutes", "label": "Check for new videos every (minutes)", "type": "number", "default": 60},
        {"id": "storage_dir", "label": "Storage folder", "type": "string", "default": "",
         "help_text": ("Leave empty to keep videos in Dispatcharr's own data folder for this "
                       "plugin. To use another folder inside the container, such as a larger disk "
                       "mapped in, enter its path; it must be empty the first time. Installs that "
                       "already store videos in /data/youtube-channels keep using it. Remove "
                       "deletes the folder in use.")},
        {"id": "port", "label": "Local port", "type": "number", "default": 8799,
         "help_text": "Used inside the container only. Change it only if something else uses it."},
    ]

    actions = [
        {"id": "preview", "label": "Preview", "button_label": "Preview", "button_color": "blue",
         "button_variant": "outline",
         "description": "Shows the channels and numbers Apply would create. Changes nothing."},
        {"id": "apply", "label": "Apply", "button_label": "Apply", "button_color": "green",
         "description": "Creates or updates the channels, and removes channels taken off the list."},
        {"id": "refresh", "label": "Refresh now", "button_label": "Refresh", "button_color": "blue",
         "async": True,
         "description": "Fetches new videos now. Runs in the background; this also runs by itself."},
        {"id": "status", "label": "Status", "button_label": "Status", "button_color": "gray",
         "description": "What each channel has stored, what is on now, and the last error."},
        {"id": "remove", "label": "Remove", "button_label": "Remove", "button_color": "red",
         "description": "Deletes this plugin's channels, guide entries and stored videos.",
         "confirm": {"required": True, "title": "Remove all YouTube channels and stored videos?",
                     "message": "This deletes the channels this plugin created and its storage folder. It cannot be undone."}},
    ]

    # external_dependencies: the release bundles yt-dlp and QuickJS and runs them. Nothing is
    # installed. filesystem_write is still needed for a storage folder outside data_dir.
    capabilities = ["persistent_service", "network_listener", "subprocess", "outbound_network",
                    "filesystem_write", "background_tasks", "external_dependencies"]

    def __init__(self) -> None:
        self._adapter_factory = Adapter.real
        self._fetcher_factory = lambda code_dir, data_dir: Fetcher(
            Path(code_dir) / "bin", tools_dir=(Path(data_dir) / "tools") if data_dir else None)

    # -- actions ---------------------------------------------------------------------------
    def run(self, action, params, context):
        action = (action or "").lower()
        logger = context.get("logger")
        log = (lambda m: logger.info("youtube_channels: %s", m)) if logger else (lambda m: None)
        try:
            data_dir = context.get("data_dir") or None
            cfg, errs = load_config(dict(context.get("settings") or {}), data_dir)
            store = Store(cfg.storage_dir)
            if action == "status":
                return {"status": "ok", "message": status_text(cfg, store)}
            if action not in ("preview", "apply", "refresh", "remove"):
                return {"status": "error", "message": f"Unknown action '{action}'"}
            adapter = self._adapter_factory()
            if action == "preview":
                return {"status": "ok", "message": preview_text(cfg, errs, store, adapter)}
            if action == "remove":
                return {"status": "ok", "message": remove_all(cfg, store, adapter),
                        "_dispatcharr": {"refresh": "ui"}}
            fetcher = self._fetcher_factory(context.get("code_dir") or Path(__file__).parent, data_dir)
            if action == "apply":
                done, problems = apply_channels(cfg, errs, store, fetcher, adapter)
                lines = done + [f"PROBLEM: {p}" for p in problems]
                if done:
                    lines.append("Videos are fetched in the background; press Refresh to start now, "
                                 "then Status to follow it.")
                status = "ok" if done and not problems else "partial" if done else "error"
                return {"status": status, "message": "\n".join(lines) or "Nothing to do."}
            if not store.read().handles():
                return {"status": "error", "message": "Nothing is set up yet. Press Apply first."}
            rep = refresh_once(cfg, store, fetcher, adapter, log=log,
                               progress=context.get("report_progress"))
            if rep.busy:
                return {"status": "ok", "message": rep.summary()}
            bad = rep.storage_error or any(not v.startswith("ok") for v in rep.per_channel.values())
            return {"status": "error" if rep.storage_error else "partial" if bad else "ok",
                    "message": rep.summary()}
        except Exception as exc:                       # report, never crash the task runner
            if logger:
                logger.exception("youtube_channels: %s failed", action)
            return {"status": "error", "message": f"{action} failed: {exc}"}

    # -- service ---------------------------------------------------------------------------
    def on_leader_acquired(self, context):
        logger = context.get("logger")
        log = (lambda m: logger.info("youtube_channels: %s", m)) if logger else (lambda m: None)
        get_settings, dispatch = context["get_settings"], context["dispatch_scheduled_task"]
        data_dir = context.get("data_dir") or None       # same storage as the actions use

        def target(stop_event):
            run_service(stop_event=stop_event, get_settings=get_settings, dispatch=dispatch, log=log,
                        data_dir=data_dir)

        context["start_service"](target, name="youtube-channels")

    def on_leader_lost(self, context):
        return None                                    # the service closes itself on its stop event

    def stop(self, context=None):
        return None
