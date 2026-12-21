# YouTube Channels (Dispatcharr plugin)

Turns each YouTube channel you list into one TV-style Dispatcharr channel. The plugin fetches that channel's newest videos, stores them on the server, and plays them back to back on a loop, with guide data showing each video's title and times.

Requires Dispatcharr 0.34.0 or later. Built and tested against 0.34.1.

## What it does

- One Dispatcharr channel per YouTube channel, in its own group, numbered from a starting number you choose.
- Checks for new uploads on a schedule. A new video plays right after the one that is on.
- Everyone who tunes in sees the same point in the loop.
- Playback is from local files. It does not use an IPTV provider connection and does not need YouTube to be reachable while you watch.
- Each video is converted once, when fetched, to the picture size chosen in Maximum resolution, 30 fps, H.264 with AAC audio, so videos join cleanly. Changing the size re-fetches stored videos on the next refresh.

## What it never touches

The plugin records the ID of every channel, stream, logo and guide entry it creates and acts only on those. It does not select channels by group or name when changing or deleting. It refuses a channel number another channel already uses, and it refuses a storage folder that already holds files it did not create.

## Settings

| Setting | Default | Notes |
|---|---|---|
| YouTube channels | empty | One per line: `@handle`, or `@handle=3005` to pin a number |
| Channel group | YouTube | Created if missing |
| Starting channel number | 3000 | |
| Videos kept per channel | 20 | Newest first; the oldest are removed as new ones arrive |
| Maximum resolution | 720p | Picture size fetched, stored and played (480p to 2160p) |
| Total storage cap (GB) | 50 | Across all channels |
| Skip Shorts | on | Skips videos under 90 seconds |
| Longest video to fetch (hours) | 4 | |
| Check for new videos every (minutes) | 60 | |
| Storage folder | empty | Empty keeps videos in Dispatcharr's data folder for this plugin. Or enter a container path, such as a larger disk mapped in; it must be empty the first time |
| Local port | 8799 | Inside the container only |

## Actions

| Action | What it does |
|---|---|
| Preview | Shows the channels and numbers Apply would create. Changes nothing |
| Apply | Creates or updates the channels. Removes a channel, and its videos, if you took it off the list |
| Refresh now | Fetches new videos in the background. Also runs by itself on the schedule |
| Status | Videos stored, what is on now, last check and last error for each channel |
| Remove | Deletes the plugin's channels, guide source and storage folder, after a confirmation |

## Install

1. Take a Dispatcharr backup.
2. Download `youtube_channels-<version>.zip` from this repository's [Releases](https://github.com/mdisturbed/dispatcharr-youtube-channels/releases). On Dispatcharr's Plugins page choose Import, pick the zip, enable the plugin and accept the listed capabilities.
3. Optional: set the storage folder. Left empty, videos go in Dispatcharr's own data folder for this plugin. To keep them on another disk, map a host folder into the container first and enter the container-side path.
4. List your channels, press Preview, then Apply, then Refresh.

If streams do not start after the first Apply, restart the Dispatcharr container once so its background service picks the plugin up.

## Good to know

- Upgrading from 0.3.0 or earlier: an install that already stores videos in `/data/youtube-channels` keeps using that folder when the storage setting is empty, so nothing is moved or lost.
- The release bundles yt-dlp and QuickJS (see `THIRD_PARTY_NOTICES.md`), which is why the plugin declares `external_dependencies`. Nothing is installed. QuickJS is copied into the plugin's data folder and made executable there; the code folder is never changed.
- The first fetch of a channel takes a while: each video is downloaded and converted.
- A viewer who is already watching keeps the playlist from when they tuned in; a newly added video appears for them after they re-tune.
- Fetching video from YouTube is against YouTube's terms of service. Whether to use this is your decision.
- Exclude the plugin's group from other plugins that probe or rename channels.

## Development

```
python3 -m pytest -q          # the playback tests need ffmpeg
python3 scripts/build_zip.py  # writes dist/youtube_channels-<version>.zip
```

`plugin.json` is generated from the `Plugin` class by `scripts/gen_manifest.py`; edit `plugin.py`, not the manifest.

## Releasing

1. Raise `version` in `youtube_channels/plugin.py` and run `python3 scripts/gen_manifest.py`.
2. Commit, then tag the commit `v<version>` (for example `v0.3.0`) and push the tag.
3. The release workflow runs the tests, builds the zip with the pinned tools and attaches it to a GitHub release for that tag.

## Support

Report problems in this repository's [issues](https://github.com/mdisturbed/dispatcharr-youtube-channels/issues).

## License

MIT. See `LICENSE`. Bundled tools keep their own licenses, listed in `youtube_channels/THIRD_PARTY_NOTICES.md`.

