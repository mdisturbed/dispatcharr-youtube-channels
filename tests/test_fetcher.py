import errno
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ytc.config import load_config
from ytc.fetcher import FetchError, Fetcher, Upload, convert_args, runnable_copy

CFG, _ = load_config({})
HAVE_FFMPEG = shutil.which("ffmpeg") is not None


class FakeRun:
    """Stands in for subprocess.run: records argument lists, plays back canned results."""

    def __init__(self, fail_on=None, stderr="", exc=None):
        self.calls, self.fail_on, self.stderr, self.exc = [], fail_on, stderr, exc

    def tool(self, args):
        joined = " ".join(map(str, args))
        return "ffprobe" if "ffprobe" in str(args[0]) else "ffmpeg" if str(args[0]) == "ffmpeg" else \
            "ytdlp" if "yt-dlp" in joined else "other"

    def __call__(self, args, **kw):
        args = [str(a) for a in args]
        self.calls.append(args)
        tool = self.tool(args)
        if self.fail_on == tool:
            if self.exc:
                raise self.exc
            return subprocess.CompletedProcess(args, 1, "", self.stderr)
        out = ""
        if tool == "ytdlp" and "--dump-json" in args:
            out = "\n".join(json.dumps(v) for v in [
                {"id": "v1", "title": "One", "description": "d1", "duration": 600, "live_status": "not_live"},
                {"id": "v2", "title": "Two", "description": None, "duration": 45},
                {"id": "v3", "title": "Live", "duration": None, "live_status": "is_live"}])
        elif tool == "ytdlp" and "--dump-single-json" in args:
            out = json.dumps({"channel": "Foo TV", "thumbnails": [
                {"id": "banner", "url": "http://x/banner.jpg"},
                {"id": "avatar_uncropped", "url": "http://x/avatar.jpg"}]})
        elif tool == "ytdlp":                                   # a download
            Path(args[args.index("-o") + 1]).write_bytes(b"mp4")
            out = "1766000000\n"
        elif tool == "ffmpeg":
            Path(args[-1]).write_bytes(b"x" * 1234)
        elif tool == "ffprobe":
            out = "612.480000\n"
        return subprocess.CompletedProcess(args, 0, out, "")


def fetcher(tmp_path, run):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    (b / "yt-dlp").write_text("#!zip")
    (b / "qjs").write_text("elf")
    return Fetcher(b, run=run, tools_dir=tmp_path / "tools")


def test_list_uploads_builds_the_documented_command(tmp_path):
    run = FakeRun()
    ups = fetcher(tmp_path, run).list_uploads("@x", 20)
    a = run.calls[0]
    assert a[1].endswith("bin/yt-dlp") and "--flat-playlist" in a and "--dump-json" in a
    assert a[a.index("--playlist-end") + 1] == "20"
    assert a[a.index("--js-runtimes") + 1] == f"quickjs:{tmp_path}/tools/qjs"
    assert a[-1] == "https://www.youtube.com/@x/videos"
    assert ups == [Upload("v1", "One", "d1", 600.0, False), Upload("v2", "Two", "", 45.0, False),
                   Upload("v3", "Live", "", None, True)]


def test_channel_info_returns_title_and_avatar(tmp_path):
    assert fetcher(tmp_path, FakeRun()).channel_info("@x") == ("Foo TV", "http://x/avatar.jpg")


def test_wanted_applies_the_spec_limits(tmp_path):
    f = fetcher(tmp_path, FakeRun())
    assert f.wanted(Upload("a", "A", "", 600.0, False), CFG) is True
    assert f.wanted(Upload("a", "A", "", 89.0, False), CFG) is False           # Short
    assert f.wanted(Upload("a", "A", "", 4 * 3600 + 1.0, False), CFG) is False  # too long
    assert f.wanted(Upload("a", "A", "", 600.0, True), CFG) is False           # live
    assert f.wanted(Upload("a", "A", "", None, False), CFG) is False           # unknown length
    no_skip, _ = load_config({"skip_shorts": False})
    assert f.wanted(Upload("a", "A", "", 45.0, False), no_skip) is True


def test_convert_args_pin_the_one_profile():
    a = convert_args("in.mp4", "out.ts.tmp", 720)
    s = " ".join(a)
    assert a[0] == "ffmpeg" and a[-1] == "out.ts.tmp" and a[a.index("-i") + 1] == "in.mp4"
    assert ("-vf scale=1280:720:force_original_aspect_ratio=decrease,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30") in s
    assert ("-c:v libx264 -preset veryfast -crf 23 -pix_fmt yuv420p -g 60 -keyint_min 60 "
            "-sc_threshold 0 -c:a aac -ar 48000 -ac 2 -b:a 160k -f mpegts") in s


def test_fetch_downloads_converts_and_cleans_up(tmp_path):
    run, dest = FakeRun(), tmp_path / "foo"
    got = fetcher(tmp_path, run).fetch(Upload("v1", "One", "d1", 600.0, False), CFG, dest)
    dl = run.calls[0]
    assert dl[dl.index("-S") + 1] == "res:720" and dl[dl.index("-o") + 1] == str(dest / "v1.part.mp4")
    assert dl[-1] == "https://www.youtube.com/watch?v=v1"
    assert got.item.path == str(dest / "v1.ts") and got.item.duration == 612.48
    assert (got.item.video_id, got.item.title, got.item.description) == ("v1", "One", "d1")
    assert got.size == 1234 and got.published == 1766000000.0
    assert sorted(p.name for p in dest.iterdir()) == ["v1.ts"]


@pytest.mark.parametrize("stderr,kind", [
    ("ERROR: [youtube] v1: Sign in to confirm you're not a bot", "blocked"),
    ("ERROR: [youtube:tab] @x: This channel does not exist", "not_found"),
    ("ERROR: unable to download: HTTP Error 404: Not Found", "not_found"),
    ("ERROR: unable to write data: [Errno 28] No space left on device", "disk"),
    ("ERROR: something odd", "other")])
def test_tool_errors_map_to_kinds(tmp_path, stderr, kind):
    with pytest.raises(FetchError) as e:
        fetcher(tmp_path, FakeRun(fail_on="ytdlp", stderr=stderr)).list_uploads("@x", 5)
    assert e.value.kind == kind


def test_missing_binary_and_full_disk_exceptions(tmp_path):
    with pytest.raises(FetchError) as e:
        fetcher(tmp_path, FakeRun(fail_on="ytdlp", exc=FileNotFoundError("python"))).list_uploads("@x", 5)
    assert e.value.kind == "tool"
    with pytest.raises(FetchError) as e:
        fetcher(tmp_path, FakeRun(fail_on="ffmpeg", exc=OSError(errno.ENOSPC, "full"))).fetch(
            Upload("v1", "One", "", 600.0, False), CFG, tmp_path / "foo")
    assert e.value.kind == "disk"


def test_failed_conversion_leaves_no_files(tmp_path):
    dest = tmp_path / "foo"
    with pytest.raises(FetchError):
        fetcher(tmp_path, FakeRun(fail_on="ffmpeg", stderr="Invalid data")).fetch(
            Upload("v1", "One", "", 600.0, False), CFG, dest)
    assert list(dest.iterdir()) == []


def test_timeout_is_reported_not_raised_raw(tmp_path):
    exc = subprocess.TimeoutExpired(cmd="yt-dlp", timeout=120)
    with pytest.raises(FetchError) as e:
        fetcher(tmp_path, FakeRun(fail_on="ytdlp", exc=exc)).list_uploads("@x", 5)
    assert e.value.kind == "other" and "timed out" in str(e.value)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("height,width", [(720, 1280), (1080, 1920)])
def test_real_conversion_gives_identical_stream_parameters(tmp_path, height, width):
    outs = []
    for n, (size, rate) in enumerate([("640x360", 25), ("1920x1080", 60)]):
        src, out = tmp_path / f"s{n}.mp4", tmp_path / f"o{n}.ts"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc=size={size}:rate={rate}", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "5", "-pix_fmt", "yuv420p", str(src)], check=True)
        subprocess.run(convert_args(str(src), str(out), height), check=True)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                "stream=codec_name,width,height,r_frame_rate,sample_rate,channels",
                                "-of", "json", str(out)], capture_output=True, text=True, check=True)
        outs.append(sorted((s.get("codec_name"), s.get("width"), s.get("height"), s.get("r_frame_rate"),
                            s.get("sample_rate"), s.get("channels"))
                           for s in json.loads(probe.stdout)["streams"]) .__repr__())
    assert outs[0] == outs[1]
    assert f"'h264', {width}, {height}, '30/1'" in outs[0] and "'aac'" in outs[0] and "'48000', 2" in outs[0]


def test_channel_lookup_is_quick_enough_for_a_button_press(tmp_path):
    seen = {}

    class Timed(FakeRun):
        def __call__(self, args, **kw):
            seen["timeout"] = kw.get("timeout")
            return super().__call__(args, **kw)

    fetcher(tmp_path, Timed()).channel_info("@x")
    assert seen["timeout"] == 25


def test_uploads_with_unsafe_ids_are_ignored(tmp_path):
    class Odd(FakeRun):
        def __call__(self, args, **kw):
            res = super().__call__(args, **kw)
            if "--dump-json" in args:
                res.stdout = "\n".join(json.dumps(v) for v in [
                    {"id": "../../etc/passwd", "title": "bad", "duration": 600},
                    {"id": "dQw4w9WgXcQ", "title": "good", "duration": 600}])
            return res

    ups = fetcher(tmp_path, Odd()).list_uploads("@x", 5)
    assert [u.video_id for u in ups] == ["dQw4w9WgXcQ"]


@pytest.mark.parametrize("height,width", [(480, 854), (720, 1280), (1080, 1920), (1440, 2560), (2160, 3840)])
def test_convert_args_follow_the_chosen_height(height, width):
    s = " ".join(convert_args("in.mp4", "out.ts.tmp", height))
    assert f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:" in s


def test_fetch_converts_to_the_configured_height(tmp_path):
    run = FakeRun()
    cfg, _ = load_config({"max_height": "1080"})
    fetcher(tmp_path, run).fetch(Upload("v1", "One", "", 600.0, False), cfg, tmp_path / "foo")
    conv = next(c for c in run.calls if c[0] == "ffmpeg")
    assert "scale=1920:1080:" in " ".join(conv)


def test_failed_refetch_leaves_the_stored_copy_alone(tmp_path):
    dest = tmp_path / "foo"
    dest.mkdir()
    (dest / "v1.ts").write_bytes(b"old copy")
    with pytest.raises(FetchError):
        fetcher(tmp_path, FakeRun(fail_on="ffmpeg", stderr="Invalid data")).fetch(
            Upload("v1", "One", "", 600.0, False), CFG, dest)
    assert [p.name for p in dest.iterdir()] == ["v1.ts"] and (dest / "v1.ts").read_bytes() == b"old copy"


def test_quickjs_copy_is_executable_and_code_folder_is_left_alone(tmp_path):
    src = tmp_path / "bin" / "qjs"
    src.parent.mkdir()
    src.write_bytes(b"v1")
    src.chmod(0o644)
    dst = runnable_copy(src, tmp_path / "tools")
    assert dst == tmp_path / "tools" / "qjs" and dst.read_bytes() == b"v1"
    assert dst.stat().st_mode & 0o111 and src.stat().st_mode & 0o777 == 0o644


def test_quickjs_copy_is_refreshed_when_the_bundled_file_changes(tmp_path):
    src = tmp_path / "qjs"
    src.write_bytes(b"v1")
    runnable_copy(src, tmp_path / "tools")
    src.write_bytes(b"v2")
    dst = runnable_copy(src, tmp_path / "tools")
    assert dst.read_bytes() == b"v2" and dst.stat().st_mode & 0o111
    assert sorted(p.name for p in (tmp_path / "tools").iterdir()) == ["qjs"]


def test_lost_execute_bit_on_the_copy_is_restored(tmp_path):
    src = tmp_path / "qjs"
    src.write_bytes(b"v1")
    dst = runnable_copy(src, tmp_path / "tools")
    dst.chmod(0o644)
    assert runnable_copy(src, tmp_path / "tools").stat().st_mode & 0o111


def test_no_data_dir_means_no_javascript_runtime(tmp_path):
    run = FakeRun()
    b = tmp_path / "bin"
    b.mkdir()
    (b / "yt-dlp").write_text("#!zip")
    (b / "qjs").write_text("elf")
    Fetcher(b, run=run).list_uploads("@x", 5)
    assert "--js-runtimes" not in run.calls[0]
